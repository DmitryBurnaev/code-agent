"""Data exchanged between code-agent and the Cursor service."""

import re
from enum import StrEnum
from typing import Literal
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:+-]{0,199}")
MAX_CURSOR_HISTORY_BYTES = 1024 * 1024


class CursorErrorCode(StrEnum):
    DISCONNECTED = "subscription_not_connected"
    NOT_CONFIGURED = "agents_not_configured"
    AUTH_FAILED = "agents_auth_failed"
    UNAVAILABLE = "upstream_unavailable"
    PROTOCOL = "upstream_error"
    TIMEOUT = "upstream_timeout"
    BUSY = "agents_busy"
    LIMIT = "subscription_usage_limit"
    MODEL_NOT_FOUND = "model_not_found"
    TOOL_UNAVAILABLE = "tool_unavailable"
    SANDBOX_UNAVAILABLE = "sandbox_unavailable"


class CursorStatus(BaseModel):
    state: Literal["logged_out", "pending", "logged_in", "error"]
    error: CursorErrorCode | None = None


class CursorLogin(BaseModel):
    url: str


class CursorModels(BaseModel):
    models: list[str]


class CursorMessage(BaseModel):
    role: Literal["system", "developer", "user", "assistant", "tool"]
    content: str | None = None
    tool_call_id: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    name: str | None = None


class CursorTool(BaseModel):
    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    description: str = ""
    parameters: dict[str, Any]


class CursorRun(BaseModel):
    model: str = Field(pattern=rf"^{MODEL_ID.pattern}$")
    messages: list[CursorMessage] = Field(min_length=1)
    tools: list[CursorTool] = Field(default_factory=list, max_length=32)
    require_tool: bool = False
    web_search: bool = False


class CursorDelta(BaseModel):
    type: Literal["delta"] = "delta"
    text: str


class CursorDone(BaseModel):
    type: Literal["done"] = "done"


class CursorToolCall(BaseModel):
    type: Literal["tool_call"] = "tool_call"
    id: str
    name: str
    arguments: str


class CursorFailure(BaseModel):
    type: Literal["error"] = "error"
    code: CursorErrorCode


def is_cursor_login_url(value: str) -> bool:
    try:
        url = urlsplit(value)
        return (
            url.scheme == "https"
            and (url.hostname in {"cursor.com", "www.cursor.com", "authenticator.cursor.sh"})
            and url.port in (None, 443)
            and url.username is None
            and url.password is None
            and not any(character.isspace() or character == "\\" for character in value)
        )
    except ValueError:
        return False
