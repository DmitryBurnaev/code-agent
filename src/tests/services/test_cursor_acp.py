"""Exercise ACP streaming and fail-closed tool permissions with a fake process."""

import asyncio
import json
from pathlib import Path
import sys
import textwrap

from agents.acp import stream_web_search

FAKE_ACP = r"""
import json
import sys

def read():
    return json.loads(sys.stdin.readline())

def send(value):
    print(json.dumps(value), flush=True)

for method in ("initialize", "authenticate", "session/new"):
    request = read()
    assert request["method"] == method
    result = {"sessionId": "test"} if method == "session/new" else {}
    send({"jsonrpc": "2.0", "id": request["id"], "result": result})
request = read()
assert request["method"] == "session/prompt"
for call_id, kind, title, expected in (
    ("search", "search", "Web search: public query", "allow"),
    ("file", "read", "Read a private file", "reject"),
    ("fake", "search", "Read file: Web search: spoof", "reject"),
):
    call = {"toolCallId": call_id, "kind": kind, "title": title, "status": "pending"}
    # Cursor reports a generic title and a different id in the update.
    send({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "tool_call", **call, "toolCallId": "update-" + call_id, "title": "Web Search"}}})
    send({"jsonrpc": "2.0", "id": call_id, "method": "session/request_permission", "params": {"toolCall": call, "options": [
        {"optionId": "allow", "kind": "allow_once"}, {"optionId": "reject", "kind": "reject_once"}
    ]}})
    response = read()
    assert response["id"] == call_id
    assert response["result"]["outcome"]["optionId"] == expected
send({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "hello"}}}})
send({"jsonrpc": "2.0", "id": request["id"], "result": {"stopReason": "end_turn"}})
"""


async def test_acp_stream_approves_only_identified_web_search(tmp_path: Path) -> None:
    script = tmp_path / "fake_acp.py"
    script.write_text(textwrap.dedent(FAKE_ACP), encoding="utf-8")
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-u",
        str(script),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    events = [json.loads(line) async for line in stream_web_search(process, tmp_path, "hello")]
    assert events == [{"type": "delta", "text": "hello"}, {"type": "done"}]
    assert await process.wait() == 0
