from typing import Any, Optional, Literal, Self, TYPE_CHECKING
from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, Field, SecretStr

from src.constants import VENDOR_DEFAULT_TIMEOUT, VENDOR_URLS, VENDOR_ID_SEPARATOR

if TYPE_CHECKING:
    from src.db.models import Vendor

__all__ = (
    "SystemInfo",
    "HealthCheck",
    "Balance",
    "Message",
    "ChatRequest",
    "LLMVendor",
    "AIModel",
    "ErrorResponse",
    "ModelListResponse",
    "ChatMessage",
    "ChatCompletionResponse",
    "ChatCompletionStreamResponse",
    "CancelCompletionResponse",
)


class SystemInfo(BaseModel):
    """System information response model."""

    status: str = "ok"
    vendors: list[str] = Field(default_factory=list)


class HealthCheck(BaseModel):
    """Health check response model."""

    status: str
    timestamp: datetime


class Balance(BaseModel):
    """A normalized balance returned by an external billing provider."""

    balance: Decimal = Field(
        description="Balance in major currency units, with two fractional digits.",
        examples=["102.12"],
    )
    currency: str | None = Field(
        default=None,
        description="ISO 4217 currency code, when supplied by the provider.",
        examples=["RUB"],
    )


class Message(BaseModel):
    """Single message in the chat history."""

    role: str = Field(
        ...,
        description="The role of the message sender (e.g. 'user', 'assistant', 'system')",
    )
    content: str | None = Field(
        default=None,
        description="The content of the message",
    )
    name: str | None = None
    tool_call_id: str | None = None
    tool_calls: list[dict[str, Any]] | None = None


class ChatRequest(BaseModel):
    """Chat completion request model."""

    model: str
    messages: list[Message]
    stream: bool = False
    temperature: float | None = None
    max_tokens: int | None = None
    top_p: float | None = None
    frequency_penalty: float | None = None
    presence_penalty: float | None = None
    stop: list[str] | None = None
    tools: list[dict[str, Any]] | None = None
    tool_choice: str | dict[str, Any] | None = None
    parallel_tool_calls: bool | None = None

    def get_extra_params(self) -> dict[str, Any]:
        """Get extra parameters for the request."""
        return {
            k: v
            for k, v in self.model_dump().items()
            if k not in {"model", "messages", "stream"} and v is not None
        }


class LLMVendor(BaseModel):
    """Vendor configuration with API keys."""

    slug: str
    api_key: SecretStr
    url: str | None = None
    auth_type: str = "Bearer"
    timeout: int = VENDOR_DEFAULT_TIMEOUT

    @classmethod
    def from_vendor(cls, vendor: "Vendor") -> Self:
        return cls(
            slug=vendor.slug,
            api_key=SecretStr(vendor.decrypted_api_key),
            url=vendor.api_url,
            timeout=vendor.timeout or VENDOR_DEFAULT_TIMEOUT,
        )

    @property
    def base_url(self) -> str:
        """Get base URL for vendor configuration."""
        url = self.url or VENDOR_URLS[self.slug]
        if not url.endswith("/"):
            url += "/"

        return url

    @property
    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"{self.auth_type} {self.api_key.get_secret_value()}"}

    def __repr__(self) -> str:
        return f"LLMVendor(vendor={self.slug}, api_key={self.api_key})"

    def __str__(self) -> str:
        return f"LLMVendor {self.slug}"


class AIModel(BaseModel):
    """AI model information."""

    id: str
    vendor: str
    vendor_id: str

    @classmethod
    def from_vendor(cls, vendor: str, model_id: str) -> Self:
        return cls(id=f"{vendor}{VENDOR_ID_SEPARATOR}{model_id}", vendor=vendor, vendor_id=model_id)


class ErrorResponse(BaseModel):
    """Base error response model"""

    error: str
    detail: Optional[str] = None


class ModelListResponse(BaseModel):
    """Response model for a list of available models."""

    data: list[AIModel]


class ChatMessage(BaseModel):
    """Chat message model."""

    role: Literal["system", "user", "assistant"]
    content: str


class ChatCompletionChoice(BaseModel):
    """Chat completion choice model."""

    index: int
    message: ChatMessage
    finish_reason: str | None = None


class ChatCompletionChunkChoice(BaseModel):
    """Chat completion chunk choice model for streaming responses."""

    index: int
    delta: ChatMessage
    finish_reason: str | None = None


class ChatCompletionResponse(BaseModel):
    """Chat completion response model."""

    id: str
    model: str
    created: int
    choices: list[ChatCompletionChoice]
    usage: dict[str, int] | None = None


class ChatCompletionStreamResponse(BaseModel):
    """Chat completion chunk model for streaming responses."""

    id: str
    model: str
    created: int
    choices: list[ChatCompletionChunkChoice]


class CancelCompletionResponse(BaseModel):
    """Response model for chat completion cancellation."""

    id: str
    model: str
    cancelled: bool = True
    created: int = Field(default_factory=lambda: int(datetime.now().timestamp()))
