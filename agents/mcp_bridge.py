"""Expose client-supplied tool schemas to Cursor without executing the tools."""

import json
from pathlib import Path
import sys
import time
from typing import Any


def main() -> None:
    tools = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    for line in sys.stdin:
        try:
            request = json.loads(line)
        except ValueError:
            continue
        if not isinstance(request, dict) or "id" not in request:
            continue
        method = request.get("method")
        result: dict[str, Any]
        if method == "initialize":
            result = {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "client-tools", "version": "1.0"},
            }
        elif method == "tools/list":
            result = {"tools": tools}
        elif method == "tools/call":
            # The parent returns Cursor's tool-call event to the client and stops
            # the process group. This server never runs the requested function.
            time.sleep(120)  # nosemgrep: arbitrary-sleep
            result = {
                "content": [{"type": "text", "text": "Client execution required."}],
                "isError": True,
            }
        else:
            result = {}
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)


if __name__ == "__main__":
    main()
