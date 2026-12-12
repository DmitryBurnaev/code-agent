"""Cursor subscription adapter and Chat Completions response translation."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Sequence
import json
import logging
import time
from typing import TYPE_CHECKING, Annotated, Any, TypeVar
from uuid import uuid4

import httpx
from anyio import CancelScope
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from agents.protocol import (
    MAX_CURSOR_HISTORY_BYTES,
    CursorDelta,
    CursorDone,
    CursorErrorCode,
    CursorFailure,
    CursorLogin,
    CursorMessage,
    CursorModels,
    CursorRun,
    CursorStatus,
    CursorTool,
    CursorToolCall,
    is_cursor_login_url,
)

if TYPE_CHECKING:
    from src.models import ChatRequest
    from src.settings import AppSettings

logger = logging.getLogger(__name__)
EVENT: TypeAdapter[CursorDelta | CursorDone | CursorToolCall | CursorFailure] = TypeAdapter(
    Annotated[
        CursorDelta | CursorDone | CursorToolCall | CursorFailure, Field(discriminator="type")
    ]
)
ModelT = TypeVar("ModelT", bound=BaseModel)
ResultT = TypeVar("ResultT")
CURSOR_COMPLETION_PREFIX = "chatcmpl-cursor-"
ERRORS = {
    CursorErrorCode.DISCONNECTED: (503, "Connect the Cursor subscription in the admin panel."),
    CursorErrorCode.NOT_CONFIGURED: (
        503,
        "Set CURSOR_AGENTS_SECRET in the application environment and restart code-agent.",
    ),
    CursorErrorCode.AUTH_FAILED: (
        503,
        "The Cursor service rejected its credentials. Check that both services use the same "
        "CURSOR_AGENTS_SECRET.",
    ),
    CursorErrorCode.UNAVAILABLE: (
        503,
        "The Cursor service is unreachable. Start the agents profile and check CURSOR_AGENTS_URL.",
    ),
    CursorErrorCode.PROTOCOL: (
        502,
        "The Cursor service returned an invalid or incomplete response.",
    ),
    CursorErrorCode.TIMEOUT: (504, "The Cursor request timed out."),
    CursorErrorCode.BUSY: (429, "The Cursor service is busy."),
    CursorErrorCode.LIMIT: (429, "The Cursor subscription usage limit was reached."),
    CursorErrorCode.MODEL_NOT_FOUND: (404, "The requested Cursor model is unavailable."),
    CursorErrorCode.TOOL_UNAVAILABLE: (
        422,
        "The model requested a tool. This test chat supports text only; web browsing and other tools are unavailable.",
    ),
    CursorErrorCode.SANDBOX_UNAVAILABLE: (
        503,
        "Cursor sandbox is unavailable in the agents container. Check sandbox support and container isolation settings.",
    ),
}


class CursorError(Exception):
    def __init__(self, code: CursorErrorCode) -> None:
        self.code = code
        self.status, self.message = ERRORS[code]
        super().__init__(code)

    def response(self) -> JSONResponse:
        return cursor_error_response(self.status, self.code, self.message)


def cursor_error_response(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "message": message, "type": code}}, status_code=status
    )


class CursorClient:
    """Use only the authenticated internal HTTP interface."""

    def __init__(self, settings: "AppSettings") -> None:
        self.settings = settings

    def _http(self) -> httpx.AsyncClient:
        secret = self.settings.cursor_agents_secret
        if secret is None or not secret.get_secret_value().strip():
            raise CursorError(CursorErrorCode.NOT_CONFIGURED)
        return httpx.AsyncClient(
            base_url=self.settings.cursor_agents_url,
            headers={"Authorization": f"Bearer {secret.get_secret_value()}"},
            timeout=httpx.Timeout(130, connect=5),
            trust_env=False,
        )

    @staticmethod
    def _check(response: httpx.Response) -> None:
        if response.is_success:
            return
        if response.status_code in (401, 403):
            raise CursorError(CursorErrorCode.AUTH_FAILED)
        try:
            failure = CursorFailure.model_validate(response.json())
        except ValidationError, ValueError:
            raise CursorError(CursorErrorCode.UNAVAILABLE) from None
        raise CursorError(failure.code)

    async def _json(self, method: str, path: str, model: type[ModelT]) -> ModelT:
        try:
            async with self._http() as http:
                response = await http.request(method, path)
                self._check(response)
                return model.model_validate_json(response.content)
        except httpx.TimeoutException:
            raise CursorError(CursorErrorCode.TIMEOUT) from None
        except httpx.HTTPError:
            raise CursorError(CursorErrorCode.UNAVAILABLE) from None
        except ValidationError:
            raise CursorError(CursorErrorCode.PROTOCOL) from None

    async def status(self) -> CursorStatus:
        return await self._json("GET", "/auth/status", CursorStatus)

    async def login(self) -> str:
        login = await self._json("POST", "/auth/login", CursorLogin)
        if not is_cursor_login_url(login.url):
            raise CursorError(CursorErrorCode.PROTOCOL)
        return login.url

    async def logout(self) -> CursorStatus:
        return await self._json("POST", "/auth/logout", CursorStatus)

    async def models(self, refresh: bool = False) -> list[str]:
        path = "/models?refresh=true" if refresh else "/models"
        catalog = await self._json("GET", path, CursorModels)
        return catalog.models

    async def run(
        self, request: CursorRun
    ) -> AsyncGenerator[CursorDelta | CursorDone | CursorToolCall]:
        try:
            async with self._http() as http:
                async with http.stream("POST", "/run", json=request.model_dump()) as response:
                    if not response.is_success:
                        await response.aread()
                        self._check(response)
                    async for line in response.aiter_lines():
                        event = EVENT.validate_json(line)
                        if isinstance(event, CursorFailure):
                            raise CursorError(event.code)
                        yield event
                        if isinstance(event, (CursorDone, CursorToolCall)):
                            return
        except httpx.TimeoutException:
            raise CursorError(CursorErrorCode.TIMEOUT) from None
        except httpx.HTTPError:
            raise CursorError(CursorErrorCode.UNAVAILABLE) from None
        except ValidationError:
            raise CursorError(CursorErrorCode.PROTOCOL) from None
        raise CursorError(CursorErrorCode.PROTOCOL)


class CursorStreamResponse(StreamingResponse):
    def __init__(
        self,
        content: AsyncGenerator[str],
        events: AsyncGenerator[CursorDelta | CursorDone | CursorToolCall],
    ) -> None:
        super().__init__(
            content,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
        self.events = events

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with CancelScope(shield=True):
                await self.events.aclose()


async def until_disconnect(operation: Awaitable[ResultT], request: Request | None) -> ResultT:
    """Stop upstream work even if the caller disconnects before a response starts."""
    if request is None:
        return await operation

    async def watch() -> None:
        while (await request.receive())["type"] != "http.disconnect":
            pass

    work = asyncio.ensure_future(operation)
    disconnect = asyncio.create_task(watch())
    try:
        finished, _ = await asyncio.wait((work, disconnect), return_when=asyncio.FIRST_COMPLETED)
        if work not in finished:
            raise CursorError(CursorErrorCode.UNAVAILABLE)
        return await work
    finally:
        for task in (work, disconnect):
            if not task.done():
                task.cancel()
        await asyncio.gather(work, disconnect, return_exceptions=True)


def _client_tools(chat: "ChatRequest") -> tuple[list[CursorTool], bool]:
    tools: list[CursorTool] = []
    for item in chat.tools or []:
        function = item.get("function")
        if item.get("type") != "function" or not isinstance(function, dict):
            raise ValueError("Invalid tool")
        if function.get("strict") is True:
            raise ValueError("Strict tool schemas are not supported")
        parameters = function.get("parameters", {"type": "object", "properties": {}})
        if not isinstance(parameters, dict) or parameters.get("type") != "object":
            raise ValueError("Invalid tool schema")
        name = function.get("name")
        if not isinstance(name, str):
            raise ValueError("Invalid tool name")
        tools.append(
            CursorTool(
                name=name,
                description=function.get("description") or "",
                parameters=parameters,
            )
        )
    if len({tool.name for tool in tools}) != len(tools):
        raise ValueError("Duplicate tools")
    choice = chat.tool_choice or "auto"
    if choice == "none":
        return [], False
    if choice == "auto":
        return tools, False
    if choice == "required":
        if not tools:
            raise ValueError("A required tool must be provided")
        return tools, True
    if isinstance(choice, dict) and choice.get("type") == "function":
        function = choice.get("function")
        if isinstance(function, dict):
            selected = [tool for tool in tools if tool.name == function.get("name")]
            if selected:
                return selected, True
    raise ValueError("Unsupported tool choice")


def _openai_tool_call(tool_call: CursorToolCall) -> dict[str, Any]:
    return {
        "id": tool_call.id,
        "type": "function",
        "function": {"name": tool_call.name, "arguments": tool_call.arguments},
    }


async def cursor_chat(
    client: CursorClient,
    chat: "ChatRequest",
    model_id: str,
    allowed_models: Sequence[str],
    request: Request | None,
    user_id: int | None,
    *,
    web_search: bool = False,
) -> Response:
    if model_id not in allowed_models:
        return CursorError(CursorErrorCode.MODEL_NOT_FOUND).response()
    raw = await request.json() if request is not None else chat.model_dump(exclude_unset=True)
    supported = {
        "model",
        "messages",
        "stream",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
    }
    unsupported = {key for key, value in raw.items() if key not in supported and value is not None}
    if unsupported:
        return cursor_error_response(
            400,
            "unsupported_parameters",
            f"Unsupported parameters: {', '.join(sorted(unsupported))}",
        )
    if any(
        message.role not in {"system", "developer", "user", "assistant", "tool"}
        or (message.content is None and not (message.role == "assistant" and message.tool_calls))
        or (message.role == "tool" and not message.tool_call_id)
        or (message.tool_calls is not None and message.role != "assistant")
        or (message.tool_call_id is not None and message.role != "tool")
        for message in chat.messages
    ):
        return cursor_error_response(
            400, "invalid_messages", "Send valid text and tool-result messages."
        )
    if (
        len(json.dumps(chat.model_dump(exclude_unset=True), ensure_ascii=False).encode())
        > MAX_CURSOR_HISTORY_BYTES
    ):
        return cursor_error_response(413, "history_too_large", "The text history is too large.")
    try:
        tools, require_tool = _client_tools(chat)
        payload = CursorRun(
            model=model_id,
            messages=[
                CursorMessage.model_validate(message.model_dump(exclude_unset=True))
                for message in chat.messages
            ],
            tools=tools,
            require_tool=require_tool,
            web_search=web_search,
        )
    except ValidationError:
        return cursor_error_response(
            400, "invalid_request", "Invalid messages, client tools, or tool choice."
        )
    except ValueError as exc:
        return cursor_error_response(400, "invalid_request", str(exc))

    async def start() -> bool:
        return model_id in await client.models()

    logger.info("Cursor chat requested user_id=%s", user_id)
    try:
        if not await until_disconnect(start(), request):
            raise CursorError(CursorErrorCode.MODEL_NOT_FOUND)
        events = client.run(payload)
        completion: dict[str, str | int] = {
            "id": f"{CURSOR_COMPLETION_PREFIX}{uuid4().hex}",
            "model": chat.model,
            "created": int(time.time()),
        }
        if chat.stream:
            try:
                first = await until_disconnect(anext(events), request)
            except BaseException:
                with CancelScope(shield=True):
                    await events.aclose()
                raise
            return CursorStreamResponse(cursor_sse(first, events, completion, user_id), events)
        try:
            text, tool_call = await until_disconnect(_collect_response(events), request)
        finally:
            with CancelScope(shield=True):
                await events.aclose()
        message: dict[str, Any] = {"role": "assistant", "content": text or None}
        if tool_call is not None:
            message["tool_calls"] = [_openai_tool_call(tool_call)]
        return JSONResponse(
            completion
            | {
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "message": message,
                        "finish_reason": "tool_calls" if tool_call is not None else "stop",
                    }
                ],
            }
        )
    except CursorError as exc:
        logger.warning("Cursor chat failed user_id=%s code=%s", user_id, exc.code)
        return exc.response()


async def _collect_response(
    events: AsyncGenerator[CursorDelta | CursorDone | CursorToolCall],
) -> tuple[str, CursorToolCall | None]:
    chunks: list[str] = []
    tool_call = None
    async for event in events:
        if isinstance(event, CursorDelta):
            chunks.append(event.text)
        elif isinstance(event, CursorToolCall):
            tool_call = event
    return "".join(chunks), tool_call


async def cursor_sse(
    first: CursorDelta | CursorDone | CursorToolCall,
    events: AsyncGenerator[CursorDelta | CursorDone | CursorToolCall],
    completion: dict[str, str | int],
    user_id: int | None,
) -> AsyncGenerator[str]:
    def chunk(delta: dict[str, Any], finish: str | None = None) -> str:
        value = completion | {
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        return f"data: {json.dumps(value, ensure_ascii=False)}\n\n"

    yield chunk({"role": "assistant"})
    event = first
    try:
        while isinstance(event, CursorDelta):
            yield chunk({"content": event.text})
            event = await anext(events)
    except CursorError as exc:
        logger.warning("Cursor stream failed user_id=%s code=%s", user_id, exc.code)
        body = json.dumps({"error": {"code": exc.code, "message": exc.message, "type": exc.code}})
        yield f"data: {body}\n\n"
        return
    if isinstance(event, CursorToolCall):
        yield chunk({"tool_calls": [_openai_tool_call(event) | {"index": 0}]})
        yield chunk({}, "tool_calls")
    else:
        yield chunk({}, "stop")
    yield "data: [DONE]\n\n"
