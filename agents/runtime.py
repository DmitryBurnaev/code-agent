"""Start the unprivileged HTTP process and supervise the local Cursor runner."""

import asyncio
from contextlib import suppress
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
from time import monotonic, sleep

from agents.app import CursorCLI
from agents.ipc import HTTP_UID, REQUEST_LIMIT, linux_peer_uid, serve_request

SOCKET_DIR = Path("/tmp/cursor-runner")
SOCKET_PATH = SOCKET_DIR / "runner.sock"
CURSOR = Path("/opt/cursor/dist-package/cursor-agent")
STATE = Path("/var/lib/cursor-agent")
RUNTIME_ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONUNBUFFERED": "1",
    "PYTHONPATH": "/app",
}


async def run_worker() -> None:
    if not os.access(CURSOR, os.X_OK):
        raise RuntimeError("Cursor CLI is unavailable")
    runner = CursorCLI(CURSOR, STATE)
    tasks: set[asyncio.Task[None]] = set()
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stopping.set)

    def connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(serve_request(runner, reader, writer, linux_peer_uid, HTTP_UID))
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    server = await asyncio.start_unix_server(
        connect, SOCKET_PATH, limit=REQUEST_LIMIT, start_serving=False
    )
    async with server:
        SOCKET_PATH.chmod(0o600)
        os.chown(SOCKET_PATH, HTTP_UID, HTTP_UID)
        await server.start_serving()
        await stopping.wait()
        server.close()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await runner.shutdown()


def supervise(http_pid: int) -> int:
    # Keep the initial Docker environment out of the worker and supervisor.
    runner = subprocess.Popen(  # nosemgrep: dangerous-subprocess-use-audit
        [sys.executable, "-m", "agents.runtime", "worker"], env=RUNTIME_ENV
    )
    children = {http_pid, runner.pid}
    stopping = False

    def stop(_signum: int, _frame: object) -> None:
        nonlocal stopping
        stopping = True
        for pid in children:
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGTERM)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    pid, _ = os.waitpid(-1, 0)
    children.discard(pid)
    result = int(not stopping)
    stop(signal.SIGTERM, None)

    deadline = monotonic() + 6
    while children and monotonic() < deadline:
        pid, _ = os.waitpid(-1, os.WNOHANG)
        if pid:
            children.discard(pid)
        else:
            sleep(0.05)  # nosemgrep: arbitrary-sleep
    for pid in children:
        with suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
    return result


def start() -> None:
    secret = os.environ.get("CURSOR_AGENTS_SECRET")
    if not secret:
        raise RuntimeError("CURSOR_AGENTS_SECRET is required")
    state_fd = os.open(STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(state_fd).st_uid != 0:
            raise RuntimeError("The Cursor state directory must be owned by root")
        os.fchmod(state_fd, stat.S_IRWXU)
    finally:
        os.close(state_fd)
    SOCKET_DIR.mkdir(mode=0o755)
    http = subprocess.Popen(  # nosemgrep: dangerous-subprocess-use-audit
        [
            sys.executable,
            "-m",
            "uvicorn",
            "agents.app:app_factory",
            "--factory",
            "--host",
            "0.0.0.0",
            "--port",
            "8080",
            "--no-access-log",
            "--workers",
            "1",
            "--timeout-graceful-shutdown",
            "3",
        ],
        env={
            **RUNTIME_ENV,
            "CURSOR_AGENTS_SECRET": secret,
            "CURSOR_RUNNER_SOCKET": str(SOCKET_PATH),
        },
        user=HTTP_UID,
        group=HTTP_UID,
        extra_groups=[],
        umask=0o077,
    )
    # Only the PID of the child just spawned is dynamic. Re-exec clears the
    # supervisor's original environment, including its initial /proc entry.
    os.execve(  # nosemgrep: dangerous-os-exec-audit,dangerous-os-exec-tainted-env-args
        sys.executable,
        [sys.executable, "-m", "agents.runtime", "supervise", str(http.pid)],
        RUNTIME_ENV,
    )


if __name__ == "__main__":
    match sys.argv[1:]:
        case []:
            start()
        case ["supervise", pid]:
            raise SystemExit(supervise(int(pid)))
        case ["worker"]:
            asyncio.run(run_worker())
        case _:
            raise SystemExit(2)
