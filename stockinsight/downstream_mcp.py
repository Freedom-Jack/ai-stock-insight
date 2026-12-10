"""On-demand Streamable HTTP client for catalog-approved reads."""

import json
from contextlib import asynccontextmanager
from datetime import timedelta
from urllib.parse import urlsplit

from .external_tools import resolve


async def allowed_reader(session, tool):
    allowed = set(tool.reads)
    available = set()
    cursor = None
    seen = set()
    for _ in range(32):
        page = await session.list_tools(cursor=cursor)
        available.update(t.name for t in page.tools if t.name in allowed)
        cursor = page.nextCursor
        if not cursor or available == allowed:
            break
        if cursor in seen:
            raise ValueError("Downstream MCP returned a repeated tool-list cursor.")
        seen.add(cursor)
    else:
        raise ValueError("Downstream MCP tool listing exceeded its page budget.")

    async def read(name, args):
        if name not in available:
            raise ValueError("Required read unavailable on the configured downstream server.")
        result = await session.call_tool(name, args)
        if result.isError:
            raise ValueError(f"Downstream read {name} failed.")
        if result.structuredContent is not None:
            return result.structuredContent
        for block in result.content:
            if block.type == "text":
                try:
                    return json.loads(block.text)
                except ValueError:
                    continue
        raise ValueError(f"Downstream read {name} returned no structured data.")
    return read


@asynccontextmanager
async def connect(scope, name, url, token):
    tool = resolve(scope, name)
    if tool.transport != "mcp":
        raise ValueError("The selected adapter does not use MCP.")
    target = urlsplit(url)
    if (not target.hostname or target.username is not None or target.password is not None or target.fragment or
            not (target.scheme == "https" or
                 target.scheme == "http" and target.hostname in ("localhost", "127.0.0.1", "::1"))):
        raise ValueError("Configure a downstream HTTPS or loopback MCP endpoint.")
    try:
        import httpx
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared.exceptions import McpError
    except ImportError as exc:
        raise ValueError("Install the locked fiscal extra for downstream MCP connections.") from exc
    headers = {"Authorization": "Bearer " + token} if token else {}
    validation_error = None
    try:
        async with httpx.AsyncClient(headers=headers, timeout=35, follow_redirects=False) as http:
            async with streamable_http_client(url, http_client=http) as (reader, writer, _):
                async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=35)) as session:
                    await session.initialize()
                    read = await allowed_reader(session, tool)
                    try:
                        yield read
                    except ValueError as exc:
                        validation_error = exc
    except (ExceptionGroup, httpx.HTTPError, McpError) as exc:
        raise ValueError(f"Could not complete the configured {tool.provider} MCP read.") from exc
    if validation_error:
        raise validation_error
