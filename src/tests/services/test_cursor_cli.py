"""Exercise the actual subprocess and private HTTP contract using a test executable."""

import asyncio
from collections.abc import AsyncGenerator, Generator
import json
import os
from pathlib import Path
import sys
import tempfile
import textwrap

import httpx
import pytest

from agents.app import CursorCLI, create_app
from agents.ipc import REQUEST_LIMIT, CLIError, RunnerClient, serve_request
from agents.protocol import CursorMessage, CursorRun, CursorTool

FAKE_CLI = r"""
import json
import os
from pathlib import Path
import sys
import time

args = sys.argv[1:]
auth = Path(os.environ["XDG_CONFIG_HOME"]) / "cursor" / "auth.json"
if args == ["login"]:
    print("Open https://cursor.com/login?challenge=fixture", flush=True)
    auth.parent.mkdir(parents=True)
    auth.write_text('{"fixture": true}')
elif args == ["logout"]:
    auth.unlink()
elif args == ["models"]:
    assert auth.is_file()
    print("Available models\nfixture - Fixture\nauto - Auto")
else:
    assert auth.is_file()
    assert args[args.index("--model") + 1] == "fixture"
    assert args[args.index("--mode") + 1] == "ask"
    assert "--trust" in args
    assert "CURSOR_AGENTS_SECRET" not in os.environ
    config = json.loads((Path(os.environ["CURSOR_CONFIG_DIR"]) / "cli-config.json").read_text())
    assert "Shell(*)" in config["permissions"]["deny"]
    instruction, history = sys.stdin.read().split("\n", 1)
    assert instruction.startswith("Continue this conversation.")
    messages = json.loads(history)
    if messages[-1]["content"] == "bad-json":
        print("secret-prompt-and-token: raw unexpected output", flush=True)
        sys.exit(0)
    if messages[-1]["content"] == "cli-error":
        print("secret-prompt-and-token: raw stderr", file=sys.stderr, flush=True)
        sys.exit(7)
    if messages[-1]["content"] == "sandbox-error":
        print("Error: Sandbox mode is enabled but not available on this system", file=sys.stderr, flush=True)
        sys.exit(1)
    print(json.dumps({"type": "system", "subtype": "init", "apiKeySource": "login"}), flush=True)
    if messages[-1]["content"] == "client-tool":
        assert "--approve-mcps" in args
        assert config["permissions"]["allow"] == ["Mcp(client-tools:*)"]
        assert "Mcp(*:*)" not in config["permissions"]["deny"]
        print(json.dumps({"type": "tool_call", "subtype": "started", "tool_call": {"getMcpToolsToolCall": {"args": {"server": "client-tools"}}}}), flush=True)
        print(json.dumps({"type": "tool_call", "subtype": "started", "tool_call": {"mcpToolCall": {"args": {"serverIdentifier": "client-tools", "toolName": "weather", "args": {"city": "Paris"}}}}}), flush=True)
        time.sleep(60)
    print(json.dumps({
        "type": "assistant", "timestamp_ms": 1,
        "message": {"content": [{"type": "text", "text": "hello"}]},
    }), flush=True)
    match messages[-1]["content"]:
        case "hold":
            time.sleep(60)
        case "quota":
            print("subscription usage limit", file=sys.stderr)
            sys.exit(1)
        case "tool":
            print(json.dumps({"type": "tool_call", "subtype": "started"}), flush=True)
            sys.exit(1)
        case "missing-result":
            sys.exit(0)
    print(json.dumps({
        "type": "assistant", "message": {"content": [{"type": "text", "text": "hello"}]},
    }), flush=True)
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "hello"}))
"""


@pytest.fixture
def cli(tmp_path: Path) -> CursorCLI:
    executable = tmp_path / "agent"
    executable.write_text(f"#!{sys.executable}\n{textwrap.dedent(FAKE_CLI)}")
    executable.chmod(0o700)
    return CursorCLI(executable, tmp_path / "auth-state", uid=os.getuid())


async def connect(cli: CursorCLI) -> None:
    assert await cli.login() == "https://cursor.com/login?challenge=fixture"
    assert cli.login_task is not None
    await asyncio.wait_for(cli.login_task, timeout=5)
    assert cli.status().state == "logged_in"


def run_request(prompt: str) -> CursorRun:
    return CursorRun(model="fixture", messages=[CursorMessage(role="user", content=prompt)])


async def test_private_api_login_catalog_run_and_logout(cli: CursorCLI) -> None:
    app = create_app(cli, "fixture-shared-secret")
    transport = httpx.ASGITransport(app)
    async with httpx.AsyncClient(transport=transport, base_url="http://agents") as client:
        assert (await client.get("/auth/status")).status_code == 401
        client.headers["Authorization"] = "Bearer fixture-shared-secret"
        login = await client.post("/auth/login")
        assert login.json() == {"url": "https://cursor.com/login?challenge=fixture"}
        assert cli.login_task is not None
        await asyncio.wait_for(cli.login_task, timeout=5)

        # A fresh runner can use only the persisted authentication state.
        restarted = CursorCLI(cli.executable, cli.state, uid=os.getuid())
        assert restarted.status().state == "logged_in"
        assert (await client.get("/models")).json() == {"models": ["fixture", "auto"]}
        response = await client.post("/run", json=run_request("test").model_dump())
        assert response.headers["content-type"] == "application/x-ndjson"
        assert [json.loads(line) for line in response.text.splitlines()] == [
            {"type": "delta", "text": "hello"},
            {"type": "done"},
        ]
        assert (await client.post("/auth/logout")).json()["state"] == "logged_out"
        assert restarted.status().state == "logged_out"
        assert (await client.get("/models")).status_code == 503


async def test_runner_rejects_parallel_work_and_cleans_up_cancelled_process(cli: CursorCLI) -> None:
    await connect(cli)
    run = cli.run(run_request("hold"))
    assert json.loads(await anext(run)) == {"type": "delta", "text": "hello"}
    process = cli.process
    assert process is not None
    assert [json.loads(line) async for line in cli.run(run_request("test"))] == [
        {"type": "error", "code": "agents_busy"}
    ]
    await run.aclose()
    assert process.returncode is not None
    assert cli.process is None
    assert not cli.lock.locked()


async def test_runner_reaps_process_on_timeout(
    cli: CursorCLI, monkeypatch: pytest.MonkeyPatch
) -> None:
    await connect(cli)
    monkeypatch.setattr("agents.app.RUN_TIMEOUT", 0.5)
    events = [json.loads(line) async for line in cli.run(run_request("hold"))]
    assert events[-1] == {"type": "error", "code": "upstream_timeout"}
    assert cli.process is None
    assert not cli.lock.locked()


@pytest.mark.parametrize(
    ("prompt", "code"), [("quota", "subscription_usage_limit"), ("tool", "tool_unavailable")]
)
async def test_runner_reports_terminal_failure(cli: CursorCLI, prompt: str, code: str) -> None:
    await connect(cli)
    events = [json.loads(line) async for line in cli.run(run_request(prompt))]
    assert events[-1] == {"type": "error", "code": code}
    assert cli.status().error == code


@pytest.mark.parametrize(
    ("prompt", "reason", "exit_code"),
    [
        ("bad-json", "invalid_json", "None"),
        ("cli-error", "cli_exit", "7"),
        ("missing-result", "missing_success_result", "0"),
        ("tool", "tool_requested", "None"),
        ("sandbox-error", "sandbox_unavailable", "1"),
    ],
)
async def test_failure_logs_safe_reason_without_cli_output(
    cli: CursorCLI, prompt: str, reason: str, exit_code: str, caplog: pytest.LogCaptureFixture
) -> None:
    await connect(cli)
    events = [json.loads(line) async for line in cli.run(run_request(prompt))]
    assert events[-1]["type"] == "error"
    assert f"reason={reason}" in caplog.text
    assert f"exit_code={exit_code}" in caplog.text
    assert "secret-prompt-and-token" not in caplog.text


async def test_runner_reports_unavailable_sandbox(cli: CursorCLI) -> None:
    await connect(cli)
    events = [json.loads(line) async for line in cli.run(run_request("sandbox-error"))]
    assert events == [{"type": "error", "code": "sandbox_unavailable"}]


async def test_runner_returns_client_tool_without_executing_it(
    cli: CursorCLI, caplog: pytest.LogCaptureFixture
) -> None:
    await connect(cli)
    payload = run_request("client-tool")
    payload.tools = [CursorTool(name="weather", parameters={"type": "object"})]
    run = cli.run(payload)
    first = json.loads(await anext(run))
    assert cli.process is None
    assert not cli.lock.locked()
    events = [first, *[json.loads(line) async for line in run]]
    assert len(events) == 1
    assert events[0]["type"] == "tool_call"
    assert events[0]["name"] == "weather"
    assert json.loads(events[0]["arguments"]) == {"city": "Paris"}
    assert events[0]["id"].startswith("call_")
    assert "Paris" not in caplog.text
    assert cli.process is None
    assert not cli.lock.locked()


@pytest.fixture
def socket_path() -> Generator[Path]:
    # Keep below sockaddr_un's path limit even with macOS's long TMPDIR.
    with tempfile.TemporaryDirectory(prefix="cursor-ipc-", dir="/tmp") as directory:
        yield Path(directory) / "runner.sock"


@pytest.fixture
async def runner_client(cli: CursorCLI, socket_path: Path) -> AsyncGenerator[RunnerClient]:
    async def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # macOS does not expose Linux SO_PEERCRED. The Linux smoke test checks actual UIDs.
        await serve_request(cli, reader, writer, lambda _writer: os.getuid(), os.getuid())

    async with await asyncio.start_unix_server(accept, socket_path, limit=REQUEST_LIMIT):
        yield RunnerClient(socket_path)


async def test_http_over_socket_preserves_login_stream_tools_and_logout(
    cli: CursorCLI, runner_client: RunnerClient
) -> None:
    app = create_app(runner_client, "fixture-shared-secret")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app),
        base_url="http://agents",
        headers={"Authorization": "Bearer fixture-shared-secret"},
    ) as client:
        assert (await client.get("/health")).json() == {"cli_available": True}
        assert (await client.post("/auth/login")).status_code == 200
        assert cli.login_task is not None
        await asyncio.wait_for(cli.login_task, timeout=5)
        assert (await client.get("/auth/status")).json()["state"] == "logged_in"
        assert (await client.get("/models?refresh=true")).json()["models"] == ["fixture", "auto"]
        payload = run_request("client-tool")
        payload.tools = [CursorTool(name="weather", parameters={"type": "object"})]
        response = await client.post("/run", json=payload.model_dump())
        assert response.headers["content-type"] == "application/x-ndjson"
        event = json.loads(response.text)
        assert event["type"] == "tool_call"
        assert event["name"] == "weather"
        assert json.loads(event["arguments"]) == {"city": "Paris"}
        assert (await client.post("/auth/logout")).json()["state"] == "logged_out"


async def test_unix_disconnect_reaps_cli_and_releases_lock(
    cli: CursorCLI, runner_client: RunnerClient
) -> None:
    await connect(cli)
    run = runner_client.run(run_request("hold"))
    assert json.loads(await anext(run)) == {"type": "delta", "text": "hello"}
    process = cli.process
    assert process is not None
    await run.aclose()
    async with asyncio.timeout(5):
        while cli.lock.locked():
            await asyncio.sleep(0.01)
    assert process.returncode is not None
    assert cli.process is None


async def test_unix_runner_rejects_another_uid(cli: CursorCLI, socket_path: Path) -> None:
    async def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await serve_request(cli, reader, writer, lambda _writer: os.getuid() + 1, os.getuid())

    async with await asyncio.start_unix_server(accept, socket_path, limit=REQUEST_LIMIT):
        with pytest.raises(CLIError) as error:
            await RunnerClient(socket_path).login()
    assert error.value.code == "upstream_unavailable"
    assert cli.login_task is None


@pytest.mark.parametrize("kind", ["file_link", "directory_link", "hard_link", "fifo"])
def test_persist_auth_rejects_untrusted_file_types(
    cli: CursorCLI, tmp_path: Path, kind: str
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    external_auth = outside / "auth.json"
    external_auth.write_bytes(b"fixture")
    config = home / ".cursor"
    auth = config / "auth.json"
    if kind == "directory_link":
        config.symlink_to(outside, target_is_directory=True)
    else:
        config.mkdir()
        match kind:
            case "file_link":
                auth.symlink_to(external_auth)
            case "hard_link":
                auth.hardlink_to(external_auth)
            case "fifo":
                os.mkfifo(auth)
    cli._save_auth(home)
    assert not (cli.state / ".cursor" / "auth.json").exists()
