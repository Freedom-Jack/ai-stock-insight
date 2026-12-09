"""Local desktop MCP transport for a personal desk or an isolated historical replay."""

import argparse
import asyncio
import hashlib
import http.client
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager
from pathlib import Path

from . import assistant, assistant_mcp, backup, db
from .storage_paths import desktop_root


_EVENT_METHODS = {"events/list", "events/subscribe", "events/unsubscribe"}


def personal_directory():
    return backup._local_path(desktop_root() / "personal")


@contextmanager
def workspace_connection(directory, personal=False, *, inspect_only=False):
    path = backup._local_path(directory / "research.sqlite3")
    if personal and path.parent != personal_directory():
        raise ValueError("Choose this Windows user's personal Stock Insight desk.")
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, isolation_level=None)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        if backup.inspecting(conn) and not inspect_only:
            raise ValueError("This restored workspace is open for inspection. Activate it on the private recovery page before assigning work.")
        profile = assistant.profile(conn)
        if personal and (db.is_fixture(conn) or profile["replay_clock"]):
            raise ValueError("The personal desk cannot target a replay.")
        if not personal and (not db.is_fixture(conn) or profile["label"] != "Historical replay · company"):
            raise ValueError("Choose a dedicated historical company replay.")
        if not profile["enabled"] or not assistant_mcp.token(path):
            raise ValueError("Enable the selected desk under the current Windows account first.")
        applied = list(conn.execute("SELECT version,sha256 FROM migrations ORDER BY version"))
        scripts = db.migrations()
        version = len(applied)
        if version > len(scripts):
            raise ValueError("This connection is older than the desk. Reconnect the Stock Insight client.")
        if any(v != i or digest != hashlib.sha256(scripts[i-1].encode()).hexdigest()
               for i, (v, digest) in enumerate(applied, 1)):
            raise ValueError("Schema checksum mismatch")
        if inspect_only:
            conn.execute("PRAGMA query_only=ON")
        if version == len(scripts):
            yield conn
        elif personal:
            # Tool discovery can run as soon as a new chat opens. Only the
            # desktop launcher owns the upgrade/backup of the running personal desk.
            # Discovery, watchlist and health read only tables present since schema 15.
            if inspect_only and version >= 15:
                yield conn
            else:
                raise ValueError("Restart the personal Stock Insight desk to apply its pending update, then reconnect.")
        else:
            with closing(db.connect(path)) as upgraded:
                yield upgraded


def package(directory, personal=False):
    # Only the local generated manifest contains the machine-specific paths.
    with workspace_connection(directory, personal, inspect_only=True):
        pass
    root = backup._local_path(directory / "desktop-marketplace")
    name = "stock-insight" if personal else "stock-insight-replay"
    display = "Stock Insight" if personal else "Stock Insight Replay"
    plugin = root / "plugins" / name
    files = {
        root / ".agents/plugins/marketplace.json": {
            "name": "stock-insight-personal" if personal else "stock-insight-local",
            "interface": {"displayName": "Stock Insight Personal" if personal else "Stock Insight Local"},
            "plugins": [{
                "name": name, "source": {"source": "local", "path": "./plugins/" + name},
                "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                "category": "Productivity",
            }],
        },
        plugin / ".codex-plugin/plugin.json": {
            "name": name, "version": "0.1.0",
            "description": "Read public evidence and submit research for your personal watchlist." if personal else "Research and follow up on an isolated historical earnings replay.",
            "mcpServers": "./.mcp.json",
            "interface": {"displayName": display},
        },
        plugin / ".mcp.json": {
            "mcpServers": {name: {
                "command": sys.executable,
                "args": ["-B", "-m", "stockinsight.desktop_mcp", "serve"] +
                        (["--personal"] if personal else ["--directory", str(directory.resolve())]),
                "cwd": str(Path(__file__).resolve().parents[1]),
            }},
        },
    }
    for path, contents in files.items():
        path = backup._local_path(path)
        serialized = json.dumps(contents, ensure_ascii=False, indent=2) + "\n"
        if path.exists():
            if path.read_text(encoding="utf-8") != serialized:
                raise ValueError(f"Existing manifest differs: {path}")
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as stream:
            stream.write(serialized)
    return root


def _personal_event_reply(directory, request):
    """Keep callback verification, renewal and revocation in the running desk process."""
    from . import launcher

    envelope = {"jsonrpc": "2.0", "id": request.id}
    try:
        if request.method == "events/list":
            with workspace_connection(directory, personal=True, inspect_only=True) as conn:
                return {**envelope, "result": assistant_mcp.rpc(conn, request.method, request.params or {})}

        session = launcher.existing_session(directory)
        key = assistant_mcp.token(directory / "research.sqlite3")
        if not session or not key:
            raise ValueError("Personal desk unavailable")
        with closing(http.client.HTTPConnection("127.0.0.1", session["port"], timeout=15)) as desk:
            desk.request("POST", "/mcp", request.model_dump_json(by_alias=True, exclude_none=True).encode(),
                         {"Content-Type": "application/json", "X-StockInsight-Key": key})
            response = desk.getresponse()
            raw = response.read(16385)
            if response.status != 200 or len(raw) > 16384:
                raise ValueError("Invalid event response")
        reply = json.loads(raw)
        if (isinstance(reply, dict) and reply.get("jsonrpc") == "2.0" and reply.get("id") == request.id
                and (isinstance(reply.get("result"), dict) != isinstance(reply.get("error"), dict))):
            return reply
    except (ValueError, OSError, sqlite3.Error, subprocess.SubprocessError, http.client.HTTPException):
        pass
    return {**envelope, "error": {"code": -32603, "message": "Open the Personal Stock Insight desk and retry the event request."}}


async def _serve_personal(directory, server, reader, writer, options):
    # The MCP 1.x SDK handles tools and session lifecycle, but its request union
    # does not recognize the Work event methods. Route just those before decoding.
    import anyio
    from mcp import types
    from mcp.shared.message import SessionMessage

    options.capabilities.events = {}
    to_sdk, sdk_reader = anyio.create_memory_object_stream(0)
    initialized = False
    async with anyio.create_task_group() as group:
        group.start_soon(server.run, sdk_reader, writer, options)
        async with to_sdk:
            async for message in reader:
                request = message.message.root if isinstance(message, SessionMessage) else None
                if isinstance(request, types.JSONRPCNotification) and request.method == "notifications/initialized":
                    initialized = True
                if not isinstance(request, types.JSONRPCRequest) or request.method not in _EVENT_METHODS:
                    await to_sdk.send(message)
                    continue
                if initialized:
                    reply = await anyio.to_thread.run_sync(_personal_event_reply, directory, request)
                else:
                    reply = {"jsonrpc": "2.0", "id": request.id,
                             "error": {"code": -32600, "message": "Initialize the MCP session first."}}
                await writer.send(SessionMessage(types.JSONRPCMessage.model_validate(reply)))


async def serve(directory, personal=False):
    from mcp import types
    from mcp.server.lowlevel import Server
    from mcp.server.stdio import stdio_server

    with workspace_connection(directory, personal, inspect_only=True):
        pass
    server = Server(
        "Stock Insight" if personal else "Stock Insight Replay",
        instructions="Use monitor_health to find the job. Claim it, read its frozen passages, compare financials "
        "and submit citations. Also inspect list_question_requests and read the selected edition and section. "
        "For a follow-up use request_followup with the same case ID, then investigate it."
        + (" On alert.qualified, call get_alert for every alert_id and immediately post each cited report and ID in the main Dot. On research.requested, use the event's job_id and case_id." if personal else ""),
    )

    @server.list_tools()
    async def list_tools():
        with workspace_connection(directory, personal, inspect_only=True) as conn:
            tools = assistant_mcp.rpc(conn, "tools/list", {}, portfolio_access=personal)["tools"]
        return [types.Tool.model_validate(tool) for tool in tools if tool["name"] != "capture_public"]

    @server.call_tool()
    async def call_tool(name, arguments):
        if name == "capture_public":
            raise ValueError("Desktop research uses the case's saved evidence.")
        with workspace_connection(directory, personal, inspect_only=name in ("monitor_health", "watchlist","get_alert")) as conn:
            result = assistant_mcp.rpc(conn, "tools/call", {"name": name, "arguments": arguments}, portfolio_access=personal)
        return types.CallToolResult.model_validate(result)

    async with stdio_server() as (reader, writer):
        options = server.create_initialization_options()
        if personal:
            await _serve_personal(directory, server, reader, writer, options)
        else:
            await server.run(reader, writer, options)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("package", "serve"))
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--directory", type=Path, help="Isolated historical replay")
    target.add_argument("--personal", action="store_true", help="Current Windows user's live personal desk")
    args = parser.parse_args(argv)
    try:
        if args.action == "package":
            if not importlib.util.find_spec("mcp"):
                parser.error("Install the locked fiscal extra for desktop MCP.")
            print(package(personal_directory() if args.personal else args.directory, args.personal))
        else:
            asyncio.run(serve(personal_directory() if args.personal else args.directory, args.personal))
    except (ValueError, sqlite3.Error, OSError) as exc:
        parser.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    main()
