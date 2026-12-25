"""Local stdio adapter. The running HTTP server owns all database access."""

import argparse
import http.client
import json
import os
import sys

from . import config


def serve(directory, port, reader, writer, *, worker=False):
    for raw in reader:
        ident = None
        notify = False
        try:
            msg = json.loads(raw)
            if not isinstance(msg, dict) or len(raw) > 256 * 1024:
                raise ValueError("Invalid local message.")
            ident = msg.get("id")
            notify = "id" not in msg
            key = os.getenv("STOCKINSIGHT_WORKER_KEY") if worker else config.secret(directory, "mcp")
            if not key:
                raise ValueError("Missing local credential.")
            con = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
            try:
                con.request("POST", "/mcp", json.dumps(msg).encode(), {"Content-Type": "application/json", "X-StockInsight-Key": key})
                resp = con.getresponse()
                if notify and resp.status == 202:
                    continue
                if resp.status != 200:
                    raise ValueError("HTTP transport refused the request.")
                result = json.loads(resp.read(2_000_001))
                if not isinstance(result, dict) or result.get("id") != ident:
                    raise ValueError("Unexpected MCP reply.")
            finally:
                con.close()
        except (ValueError, OSError, http.client.HTTPException):
            if notify:
                continue
            result = {"jsonrpc": "2.0", "id": ident, "error": {"code": -32603, "message": "Local Stock Insight MCP is unavailable."}}
        writer.write(json.dumps(result, ensure_ascii=True) + "\n")
        writer.flush()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("serve",))
    # Older desktop bridge configurations name the default mode explicitly.
    p.add_argument("--personal", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--worker", action="store_true", help="Use only the separate STOCKINSIGHT_WORKER_KEY.")
    p.add_argument("--port", type=int, default=int(os.getenv("STOCKINSIGHT_DESK_PORT", "8765")))
    args = p.parse_args(argv)
    serve(config.data_dir(), args.port, sys.stdin, sys.stdout, worker=args.worker)


if __name__ == "__main__":
    main()
