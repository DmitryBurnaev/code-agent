"""Pass validated Cursor operations over a private Unix stream socket."""

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing, suppress
from enum import StrEnum
import logging
from pathlib import Path
import socket
import struct
from typing import Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, ValidationError

from agents.protocol import (
    MAX_CURSOR_HISTORY_BYTES,
    CursorErrorCode,
    CursorFailure,
    CursorLogin,
    CursorModels,
    CursorRun,
    CursorStatus,
)

logger = logging.getLogger(__name__)
HTTP_UID = 1009
REQUEST_LIMIT = MAX_CURSOR_HISTORY_BYTES + 128
RESPONSE_LIMIT = 8 * MAX_CURSOR_HISTORY_BYTES
CONNECT_TIMEOUT = 5
RESPONSE_TIMEOUT = 130
PeerUID = Callable[[asyncio.StreamWriter], int]
Message = TypeVar("Message", bound=BaseModel)
REJECTED_CONNECTION = (OSError, ValueError)


class CLIError(Exception):
    def __init__(
        self,
        code: CursorErrorCode,
        status: int = 502,
        *,
        reason: str = "unspecified",
        exit_code: int | None = None,
    ) -> None:
        self.code = code
        self.status = status
        self.reason = reason
        self.exit_code = exit_code
        super().__init__(code)


class CursorRunner(Protocol):
    async def get_status(self) -> CursorStatus: ...
    async def health(self) -> bool: ...
    async def login(self) -> str: ...
    async def logout(self) -> CursorStatus: ...
    async def models(self, refresh: bool) -> list[str]: ...
    def run(self, payload: CursorRun) -> AsyncGenerator[str]: ...


class Operation(StrEnum):
    HEALTH = "health"
    STATUS = "status"
    LOGIN = "login"
    LOGOUT = "logout"
    MODELS = "models"
    RUN = "run"


class RunnerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: Operation
    refresh: bool = False
    run: CursorRun | None = None


class Failure(BaseModel):
    status: int
    code: CursorErrorCode


class Ready(BaseModel):
    cli_available: bool


def linux_peer_uid(writer: asyncio.StreamWriter) -> int:
    peer = writer.get_extra_info("socket")
    credentials = struct.Struct("iII")
    _, uid, _ = credentials.unpack(
        peer.getsockopt(socket.SOL_SOCKET, getattr(socket, "SO_PEERCRED"), credentials.size)
    )
    return int(uid)


async def close_writer(writer: asyncio.StreamWriter) -> None:
    writer.close()
    with suppress(OSError):
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT):
                await writer.wait_closed()
        except TimeoutError:
            writer.transport.abort()


async def serve_request(
    runner: CursorRunner,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    peer_uid: PeerUID,
    allowed_uid: int,
) -> None:
    """Keep the request protocol independent of HTTP and close on every terminal outcome."""
    try:
        if peer_uid(writer) != allowed_uid:
            return
        async with asyncio.timeout(CONNECT_TIMEOUT):
            line = await reader.readline()
        if not line.endswith(b"\n") or len(line) > REQUEST_LIMIT:
            return
        request = RunnerRequest.model_validate_json(line)
        if request.operation == Operation.RUN:
            if request.run is None or (
                len(request.run.model_dump_json().encode()) > MAX_CURSOR_HISTORY_BYTES
            ):
                return
            await stream_run(runner, request.run, reader, writer)
        else:
            if request.run is not None:
                return
            try:
                match request.operation:
                    case Operation.HEALTH:
                        response: BaseModel = Ready(cli_available=await runner.health())
                    case Operation.STATUS:
                        response = await runner.get_status()
                    case Operation.LOGIN:
                        response = CursorLogin(url=await runner.login())
                    case Operation.LOGOUT:
                        response = await runner.logout()
                    case Operation.MODELS:
                        response = CursorModels(models=await runner.models(request.refresh))
            except CLIError as exc:
                response = Failure(status=exc.status, code=exc.code)
            writer.write(response.model_dump_json().encode() + b"\n")
            async with asyncio.timeout(CONNECT_TIMEOUT):
                await writer.drain()
    except REJECTED_CONNECTION:
        pass
    except Exception as exc:
        logger.error("Cursor runner operation failed type=%s", type(exc).__name__)
    finally:
        await close_writer(writer)


async def stream_run(
    runner: CursorRunner,
    payload: CursorRun,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
) -> None:
    async def forward() -> None:
        async with aclosing(runner.run(payload)) as events:
            async for event in events:
                writer.write(event.encode())
                async with asyncio.timeout(CONNECT_TIMEOUT):
                    await writer.drain()

    work = asyncio.create_task(forward())
    disconnect = asyncio.create_task(reader.read(1))
    try:
        await asyncio.wait((work, disconnect), return_when=asyncio.FIRST_COMPLETED)
        if work.done():
            await work
    finally:
        for task in (work, disconnect):
            if not task.done():
                task.cancel()
        await asyncio.gather(work, disconnect, return_exceptions=True)


class RunnerClient:
    def __init__(self, path: Path) -> None:
        self.path = path

    async def _exchange(self, request: RunnerRequest) -> AsyncGenerator[bytes]:
        data = request.model_dump_json(exclude_defaults=True).encode() + b"\n"
        writer = None
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT):
                reader, writer = await asyncio.open_unix_connection(self.path, limit=RESPONSE_LIMIT)
                writer.write(data)
                await writer.drain()
            while line := await asyncio.wait_for(reader.readline(), RESPONSE_TIMEOUT):
                if not line.endswith(b"\n"):
                    raise CLIError(CursorErrorCode.PROTOCOL)
                yield line
        except TimeoutError:
            raise CLIError(CursorErrorCode.TIMEOUT, 504) from None
        except OSError:
            raise CLIError(CursorErrorCode.UNAVAILABLE, 503) from None
        except ValueError:
            raise CLIError(CursorErrorCode.PROTOCOL) from None
        finally:
            if writer is not None:
                await close_writer(writer)

    async def _request(self, request: RunnerRequest, model: type[Message]) -> Message:
        async with aclosing(self._exchange(request)) as lines:
            line = await anext(lines, None)
            if line is None:
                raise CLIError(CursorErrorCode.UNAVAILABLE, 503)
            try:
                failure = Failure.model_validate_json(line)
            except ValidationError:
                try:
                    return model.model_validate_json(line)
                except ValidationError:
                    raise CLIError(CursorErrorCode.PROTOCOL) from None
            raise CLIError(failure.code, failure.status)

    async def get_status(self) -> CursorStatus:
        return await self._request(RunnerRequest(operation=Operation.STATUS), CursorStatus)

    async def health(self) -> bool:
        ready = await self._request(RunnerRequest(operation=Operation.HEALTH), Ready)
        return ready.cli_available

    async def login(self) -> str:
        login = await self._request(RunnerRequest(operation=Operation.LOGIN), CursorLogin)
        return login.url

    async def logout(self) -> CursorStatus:
        return await self._request(RunnerRequest(operation=Operation.LOGOUT), CursorStatus)

    async def models(self, refresh: bool) -> list[str]:
        models = await self._request(
            RunnerRequest(operation=Operation.MODELS, refresh=refresh), CursorModels
        )
        return models.models

    async def run(self, payload: CursorRun) -> AsyncGenerator[str]:
        try:
            async with aclosing(
                self._exchange(RunnerRequest(operation=Operation.RUN, run=payload))
            ) as lines:
                async for line in lines:
                    yield line.decode()
            # The proxy already treats an EOF without a terminal event as a protocol error.
        except (CLIError, UnicodeDecodeError) as exc:
            code = exc.code if isinstance(exc, CLIError) else CursorErrorCode.PROTOCOL
            yield CursorFailure(code=code).model_dump_json() + "\n"
