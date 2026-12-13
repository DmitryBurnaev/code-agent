"""Verify the Cursor container boundary using a disposable state directory and test secret."""

import errno
from http.client import HTTPConnection
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
from time import monotonic, sleep

from agents.runtime import CURSOR, SOCKET_PATH, STATE

TEST_SECRET = "cursor-container-smoke-only"


def check_as_user(uid: int, code: str, *args: str) -> None:
    subprocess.run(
        [sys.executable, "-c", code, *args],
        user=uid,
        group=uid,
        extra_groups=[],
        env={"PATH": "/usr/local/bin:/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"},
        check=True,
        timeout=10,
    )


def get_health(secret: str) -> int:
    connection = HTTPConnection("127.0.0.1", 8080, timeout=1)
    try:
        connection.request("GET", "/health", headers={"Authorization": f"Bearer {secret}"})
        return connection.getresponse().status
    finally:
        connection.close()


def find_worker(supervisor: int) -> tuple[Path, Path]:
    deadline = monotonic() + 10
    while monotonic() < deadline:
        children = Path(f"/proc/{supervisor}/task/{supervisor}/children").read_text().split()
        processes = {Path(f"/proc/{pid}") for pid in children}
        workers = [proc for proc in processes if b"\0worker\0" in (proc / "cmdline").read_bytes()]
        http = [proc for proc in processes if b"\0uvicorn\0" in (proc / "cmdline").read_bytes()]
        try:
            if workers and http and get_health(TEST_SECRET) == 200:
                return workers[0], http[0]
        except OSError:
            pass
        sleep(0.1)
    raise RuntimeError("The Cursor container did not become ready")


def verify_boundary(supervisor: int) -> None:
    worker, http = find_worker(supervisor)
    assert get_health("wrong") == 401
    http_status = dict(
        line.split(":", 1) for line in (http / "status").read_text().splitlines() if ":" in line
    )
    assert http_status["Uid"].split() == ["1009"] * 4
    assert http_status["Gid"].split() == ["1009"] * 4
    assert not any(int(http_status[key], 16) for key in ("CapEff", "CapPrm", "CapAmb"))
    assert http_status["NoNewPrivs"].strip() == "1"
    for process in (Path(f"/proc/{supervisor}"), worker):
        assert b"CURSOR_AGENTS_SECRET=" not in (process / "environ").read_bytes()

    check_as_user(
        1009,
        "import os, sys; assert not os.access(sys.argv[1], os.R_OK)",
        str(STATE),
    )
    check_as_user(
        1008,
        "import os, sys; "
        "assert 'CURSOR_AGENTS_SECRET' not in os.environ; "
        "assert all(not os.access(path, os.R_OK) for path in sys.argv[1:]); "
        "assert not os.access('/tmp/cursor-runner/runner.sock', os.W_OK)",
        str(STATE),
        str(http / "environ"),
    )
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(2)
        peer.connect(str(SOCKET_PATH))
        try:
            peer.sendall(b'{"operation":"status"}\n')
            assert peer.recv(1) == b""
        except OSError as exc:
            assert exc.errno in {errno.EPIPE, errno.ECONNRESET}
    print("HTTP, process capabilities, socket UID and secret isolation passed", flush=True)

    subprocess.run(
        [str(CURSOR), "sandbox", "run", "/bin/true"],
        user=1008,
        group=1008,
        extra_groups=[],
        env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "NO_COLOR": "1"},
        cwd="/tmp",
        check=True,
        timeout=20,
    )
    print("Cursor sandbox passed", flush=True)

    os.kill(int(worker.name), signal.SIGTERM)


if __name__ == "__main__":
    with subprocess.Popen(
        [sys.executable, "-m", "agents.runtime"],
        env={**os.environ, "CURSOR_AGENTS_SECRET": TEST_SECRET},
    ) as supervisor:
        try:
            verify_boundary(supervisor.pid)
            assert supervisor.wait(timeout=10) == 1
            print("Supervisor exits when the runner stops", flush=True)
        finally:
            if supervisor.poll() is None:
                supervisor.terminate()
                supervisor.wait(timeout=10)
