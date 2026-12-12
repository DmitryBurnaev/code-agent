"""Stream Cursor ACP responses while approving only explicit web searches."""

import asyncio
from collections.abc import AsyncGenerator
import json
from pathlib import Path
from typing import Any

from agents.protocol import CursorDelta, CursorDone


class ACPError(Exception):
    """An ACP protocol or process failure without upstream payloads."""


async def stream_web_search(
    process: asyncio.subprocess.Process, workspace: Path, prompt: str
) -> AsyncGenerator[str]:
    stdin, stdout, stderr = process.stdin, process.stdout, process.stderr
    assert stdin is not None and stdout is not None and stderr is not None

    async def send(value: dict[str, Any]) -> None:
        stdin.write((json.dumps(value, ensure_ascii=False) + "\n").encode())
        await stdin.drain()

    async def drain_stderr() -> None:
        while await stderr.read(4096):
            pass

    async def request(request_id: int, method: str, params: dict[str, Any]) -> None:
        await send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})

    reader = asyncio.create_task(drain_stderr())
    try:
        await request(
            1,
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {
                    "fs": {"readTextFile": False, "writeTextFile": False},
                    "terminal": False,
                },
                "clientInfo": {"name": "code-agent", "version": "1"},
            },
        )
        async for line in stdout:
            try:
                message = json.loads(line)
            except ValueError:
                raise ACPError("invalid_json") from None
            if not isinstance(message, dict):
                raise ACPError("invalid_message")
            method = message.get("method")
            if method == "session/update":
                update = message.get("params", {}).get("update", {})
                if not isinstance(update, dict):
                    raise ACPError("invalid_update")
                if update.get("sessionUpdate") == "agent_message_chunk":
                    content = update.get("content")
                    if isinstance(content, dict) and content.get("type") == "text":
                        text = content.get("text")
                        if isinstance(text, str) and text:
                            yield CursorDelta(text=text).model_dump_json() + "\n"
                continue
            if method == "session/request_permission":
                params = message.get("params", {})
                call = params.get("toolCall", {}) if isinstance(params, dict) else {}
                options = params.get("options", []) if isinstance(params, dict) else []
                if not isinstance(call, dict) or not isinstance(options, list):
                    raise ACPError("invalid_permission")
                title = call.get("title")
                approved = (
                    call.get("kind") == "search"
                    and isinstance(title, str)
                    and title.startswith("Web search: ")
                )
                kind = "allow_once" if approved else "reject_once"
                selected = next(
                    (
                        option.get("optionId")
                        for option in options
                        if isinstance(option, dict)
                        and option.get("kind") == kind
                        and isinstance(option.get("optionId"), str)
                    ),
                    None,
                )
                outcome = (
                    {"outcome": "selected", "optionId": selected}
                    if selected
                    else {"outcome": "cancelled"}
                )
                await send(
                    {"jsonrpc": "2.0", "id": message.get("id"), "result": {"outcome": outcome}}
                )
                continue
            if method is not None and "id" in message:
                await send(
                    {
                        "jsonrpc": "2.0",
                        "id": message["id"],
                        "error": {"code": -32601, "message": "Method not supported"},
                    }
                )
                continue
            request_id = message.get("id")
            if request_id not in {1, 2, 3, 4}:
                continue
            result = message.get("result")
            if "error" in message or not isinstance(result, dict):
                raise ACPError("request_failed")
            if request_id == 1:
                await request(2, "authenticate", {"methodId": "cursor_login"})
            elif request_id == 2:
                await request(3, "session/new", {"cwd": str(workspace), "mcpServers": []})
            elif request_id == 3:
                session_id = result.get("sessionId")
                if not isinstance(session_id, str) or not session_id:
                    raise ACPError("invalid_session")
                await request(
                    4,
                    "session/prompt",
                    {"sessionId": session_id, "prompt": [{"type": "text", "text": prompt}]},
                )
            elif request_id == 4:
                if result.get("stopReason") != "end_turn":
                    raise ACPError("incomplete_turn")
                yield CursorDone().model_dump_json() + "\n"
                return
        raise ACPError("unexpected_eof")
    finally:
        if not reader.done():
            reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
