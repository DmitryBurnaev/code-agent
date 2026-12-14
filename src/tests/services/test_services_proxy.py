from typing import Any, AsyncGenerator, AsyncIterator, Generator, cast
from unittest.mock import Mock, AsyncMock, patch

import json
import httpx
import pytest
from fastapi import Response
from fastapi.responses import StreamingResponse

from src.constants import VendorSlug
from src.settings import AppSettings
from src.models import ChatRequest, Message
from src.exceptions import VendorProxyError
from src.services.proxy import ProxyService, ProxyRequestData, ProxyEndpoint

pytestmark = pytest.mark.asyncio


@pytest.fixture
def request_data() -> ProxyRequestData:
    return ProxyRequestData(
        method="POST",
        headers={"Content-Type": "application/json"},
        query_params={},
        body=ChatRequest(
            messages=[Message(role="user", content="Hello")],
            model="openai:gpt-4",
            stream=False,
        ),
    )


@pytest.fixture
def stream_request_data() -> ProxyRequestData:
    return ProxyRequestData(
        method="POST",
        headers={"Content-Type": "application/json"},
        query_params={},
        body=ChatRequest(
            messages=[Message(role="user", content="Hello")],
            model="openai:gpt-4",
            stream=True,
        ),
    )


@pytest.fixture
def mock_response() -> AsyncMock:
    mock_response = AsyncMock(spec=httpx.Response)
    mock_response.status_code = 200
    mock_response.content = b'{"response": "Hello!"}'
    mock_response.headers = {"Content-Type": "application/json"}
    return mock_response


@pytest.fixture
def mock_stream_response() -> AsyncMock:
    default_content = (
        b'data: {"id": "test-1", "choices": [{"delta": {"content": "Hello"}}]}\n\ndata: [DONE]\n\n'
    )

    async def mock_aiter_bytes() -> AsyncIterator[bytes]:
        content = resp.content or default_content
        for chunk in content.split(b"\n\n"):
            if chunk.startswith(b"ERROR: "):
                raise RuntimeError(chunk.lstrip(b"ERROR: "))
            if chunk:
                yield chunk + b"\n\n"

    resp = AsyncMock(spec=httpx.Response)
    resp.status_code = 201
    resp.aiter_bytes = mock_aiter_bytes
    resp.content = default_content
    resp.headers = {"Content-Type": "text/event-stream"}
    return resp


@pytest.fixture
def mock_http_client(mock_response: AsyncMock) -> AsyncMock:
    mock_client = AsyncMock(spec=httpx.AsyncClient)
    mock_client.build_request = Mock(return_value=Mock(spec=httpx.Request))
    mock_client.send = AsyncMock(return_value=mock_response)
    return mock_client


@pytest.fixture
async def proxy_service(
    app_settings_test: AppSettings, mock_http_client: AsyncMock
) -> AsyncGenerator[ProxyService, Any]:
    async with ProxyService(app_settings_test, mock_http_client) as service:
        yield service


@pytest.fixture
def mock_stream_http_client(mock_stream_response: AsyncMock) -> AsyncMock:
    mock_client = AsyncMock(spec=httpx.AsyncClient)
    mock_client.build_request = Mock(return_value=Mock(spec=httpx.Request))
    mock_client.send = AsyncMock(return_value=mock_stream_response)
    return mock_client


@pytest.fixture(autouse=True)
def mock_decrypt_vendor_key() -> Generator[None, Any, None]:
    with patch("src.modules.encrypt.encryption.VendorKeyEncryption.decrypt") as mock_decrypt:
        mock_decrypt.return_value = "decrypted-vendor-key"
        yield


@pytest.fixture
async def stream_proxy_service(
    app_settings_test: AppSettings, mock_stream_http_client: AsyncMock
) -> AsyncGenerator[ProxyService, Any]:
    async with ProxyService(app_settings_test, mock_stream_http_client) as service:
        yield service


class TestProxyService:

    @pytest.mark.parametrize("stream", [False, True])
    async def test_forward_openai_client_tools_and_results(
        self,
        request_data: ProxyRequestData,
        proxy_service: ProxyService,
        mock_http_client: AsyncMock,
        mock_response: AsyncMock,
        stream: bool,
    ) -> None:
        payload = {
            "model": "openai:gpt-4",
            "stream": stream,
            "messages": [
                {"role": "user", "content": "Weather?"},
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "weather", "arguments": "{}"},
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": "call_1", "content": "sunny"},
            ],
            "tools": [
                {
                    "type": "function",
                    "function": {"name": "weather", "parameters": {"type": "object"}},
                }
            ],
            "tool_choice": "auto",
        }
        request_data.body = ChatRequest.model_validate(payload)
        if stream:

            async def chunks() -> AsyncIterator[bytes]:
                yield b'data: {"id":"call-test","choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_2"}]}}]}\n\n'
                yield b"data: [DONE]\n\n"

            mock_response.aiter_bytes = chunks
        else:
            mock_response._content = b'{"choices":[{"message":{"tool_calls":[{"id":"call_2"}]},"finish_reason":"tool_calls"}]}'
            mock_response.content = mock_response._content
        response = await proxy_service.handle_request(request_data, ProxyEndpoint.CHAT_COMPLETION)
        call = mock_http_client.build_request.call_args
        assert call.kwargs["json"] == payload | {"model": "gpt-4"}
        if stream:
            assert isinstance(response, StreamingResponse)
            content = b"".join(
                [
                    bytes(part) if not isinstance(part, str) else part.encode()
                    async for part in response.body_iterator
                ]
            )
            assert b'"tool_calls"' in content
        else:
            assert isinstance(response, Response)
            assert json.loads(bytes(response.body))["choices"][0]["finish_reason"] == "tool_calls"

    async def test_handle_request_regular(
        self,
        request_data: ProxyRequestData,
        proxy_service: ProxyService,
        mock_response: AsyncMock,
    ) -> None:
        mock_response.content = (
            b'{"id": "test-1", "choices": [{"delta": {"content": "Hello"}}]}\n\n'
        )

        response = await proxy_service.handle_request(request_data, ProxyEndpoint.CHAT_COMPLETION)

        assert isinstance(response, Response)
        assert response.status_code == 200
        assert (
            response.body == b'{"id": "test-1", "choices": [{"delta": {"content": "Hello"}}]}\n\n'
        )
        assert response.headers["Content-Type"] == "application/json"

    async def test_handle_request_streaming(
        self,
        stream_request_data: ProxyRequestData,
        stream_proxy_service: ProxyService,
        mock_stream_response: AsyncMock,
    ) -> None:

        stream_request_data.body = ChatRequest(
            messages=[Message(role="user", content="Hello")],
            model="deepseek:deepseek-chat",
            stream=True,
        )
        completion_id = "fdc42f0f-b8ac-434d-b921-018701b8c2ba"
        content = (
            "data: {"
            '"id":"$completion_id","object":"chat.completion.chunk","created":1748172086,'
            '"model":"deepseek-chat","system_fingerprint":"fp_8802369eaa_prod0425fp8",'
            '"choices":[{"index":0,"delta":{"content":"Deep: \xd0\xb2\xd0\xb5\xd1\x82"},'
            '"logprobs":null,"finish_reason":null}]'
            "}\n\n"
        )
        content = content.replace("$completion_id", completion_id)
        mock_stream_response.content = content.encode()

        response = await stream_proxy_service.handle_request(
            stream_request_data,
            endpoint=ProxyEndpoint.CHAT_COMPLETION,
        )
        assert isinstance(response, StreamingResponse)
        assert response.status_code == 201
        assert response.headers["Content-Type"] == "text/event-stream"
        assert response.headers["Cache-Control"] == "no-cache"
        assert response.headers["Connection"] == "keep-alive"

        actual_response_chunks: list[str] = []
        async for data in response.body_iterator:
            actual_response_chunks.append(data.decode())  # type: ignore

        assert content in actual_response_chunks

        vendor = stream_proxy_service._cache_get_vendor(completion_id)
        assert vendor == str(VendorSlug.DEEPSEEK)

    async def test_handle_request_no_body(self, proxy_service: ProxyService) -> None:
        request_data = ProxyRequestData(
            method="POST",
            headers={},
            query_params={},
            body=None,
        )

        with pytest.raises(VendorProxyError, match="Request body is required"):
            await proxy_service.handle_request(
                request_data,
                endpoint=ProxyEndpoint.CHAT_COMPLETION,
            )

    async def test_handle_request_invalid_model(
        self,
        request_data: ProxyRequestData,
        proxy_service: ProxyService,
    ) -> None:
        request_data.body.model = "invalid-model"  # type: ignore

        with pytest.raises(VendorProxyError, match="Invalid model format"):
            await proxy_service.handle_request(
                request_data,
                endpoint=ProxyEndpoint.CHAT_COMPLETION,
            )

    async def test_handle_request_unknown_vendor(
        self,
        request_data: ProxyRequestData,
        proxy_service: ProxyService,
    ) -> None:
        request_data.body.model = "unknown:gpt-4"  # type: ignore

        with pytest.raises(VendorProxyError, match="Unable to find vendor 'unknown'"):
            await proxy_service.handle_request(
                request_data,
                endpoint=ProxyEndpoint.CHAT_COMPLETION,
            )

    async def test_handle_request_cancellation(
        self,
        request_data: ProxyRequestData,
        proxy_service: ProxyService,
        mock_http_client: AsyncMock,
        mock_response: AsyncMock,
    ) -> None:
        completion_id = "test-completion"
        proxy_service._cache_set_vendor(completion_id, VendorSlug.OPENAI)

        mock_response.content = b'{"status": "cancelled"}'
        mock_http_client.send.return_value = mock_response

        request_data.completion_id = completion_id
        response = await proxy_service.handle_request(
            request_data,
            endpoint=ProxyEndpoint.CANCEL_CHAT_COMPLETION,
        )

        assert isinstance(response, Response)
        assert response.status_code == 200
        assert response.body == b'{"status": "cancelled"}'

    async def test_handle_request_cancellation_no_id(
        self,
        request_data: ProxyRequestData,
        proxy_service: ProxyService,
    ) -> None:
        with pytest.raises(VendorProxyError, match="completion_id is required"):
            await proxy_service.handle_request(
                request_data,
                endpoint=ProxyEndpoint.CANCEL_CHAT_COMPLETION,
            )

    async def test_handle_request_streaming_error(
        self,
        stream_request_data: ProxyRequestData,
        stream_proxy_service: ProxyService,
        mock_stream_response: AsyncMock,
    ) -> None:
        content = [
            'data: {"id": "test-1", "choices": [{"delta": {"content": "Hello"}}]}\n\n',
            "ERROR: Stream error\n\n",
        ]
        mock_stream_response.content = "".join(content).encode()

        response = await stream_proxy_service.handle_request(
            stream_request_data,
            endpoint=ProxyEndpoint.CHAT_COMPLETION,
        )

        assert isinstance(response, StreamingResponse)
        assert response.status_code == 201
        assert response.headers["Content-Type"] == "text/event-stream"

    async def test_handle_request_streaming_empty(
        self,
        stream_request_data: ProxyRequestData,
        stream_proxy_service: ProxyService,
        mock_stream_response: AsyncMock,
    ) -> None:

        async def mock_aiter_bytes() -> AsyncGenerator[bytes]:
            # noinspection PyUnreachableCode
            if False:  # This ensures the generator is async
                yield b""

        mock_stream_response.aiter_bytes = mock_aiter_bytes

        response = await stream_proxy_service.handle_request(
            stream_request_data,
            endpoint=ProxyEndpoint.CHAT_COMPLETION,
        )
        assert isinstance(response, StreamingResponse)
        async for _ in response.body_iterator:
            pass

    async def test_handle_request_streaming_headers(
        self,
        stream_request_data: ProxyRequestData,
        stream_proxy_service: ProxyService,
        mock_stream_response: AsyncMock,
    ) -> None:
        mock_stream_response.headers = {
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Custom-Header": "test",
        }

        response = await stream_proxy_service.handle_request(
            stream_request_data,
            endpoint=ProxyEndpoint.CHAT_COMPLETION,
        )

        assert isinstance(response, StreamingResponse)
        assert response.status_code == 201
        assert response.headers["Content-Type"] == "text/event-stream"
        assert response.headers["Cache-Control"] == "no-cache"
        assert response.headers["Connection"] == "keep-alive"
        assert response.headers["X-Custom-Header"] == "test"

    async def test_handle_request_timeout(
        self,
        request_data: ProxyRequestData,
        proxy_service: ProxyService,
        mock_http_client: AsyncMock,
    ) -> None:
        request_data.timeout = 0.1
        mock_http_client.send.side_effect = httpx.TimeoutException("Request timed out")

        with pytest.raises(VendorProxyError, match="Request timeout"):
            await proxy_service.handle_request(
                request_data,
                endpoint=ProxyEndpoint.CHAT_COMPLETION,
            )

    async def test_handle_request_streaming_timeout(
        self,
        stream_request_data: ProxyRequestData,
        stream_proxy_service: ProxyService,
        mock_stream_http_client: AsyncMock,
        mock_stream_response: AsyncMock,
    ) -> None:
        stream_request_data.timeout = 0.1
        mock_stream_http_client.send.side_effect = httpx.TimeoutException("Stream timed out")

        with pytest.raises(VendorProxyError, match="Stream timeout"):
            await stream_proxy_service.handle_request(
                stream_request_data,
                endpoint=ProxyEndpoint.CHAT_COMPLETION,
            )

    async def test_handle_request_error_status(
        self,
        request_data: ProxyRequestData,
        proxy_service: ProxyService,
        mock_response: AsyncMock,
    ) -> None:
        mock_response.status_code = 429
        mock_response.content = json.dumps(
            {
                "error": {
                    "message": "Rate limit exceeded",
                    "type": "rate_limit_error",
                }
            }
        ).encode()

        response = await proxy_service.handle_request(
            request_data,
            endpoint=ProxyEndpoint.CHAT_COMPLETION,
        )

        assert isinstance(response, Response)
        assert response.status_code == 429
        assert response.headers["Content-Type"] == "application/json"
        response_body: bytes = cast(bytes, response.body)
        assert json.loads(response_body.decode())["error"]["type"] == "rate_limit_error"

    async def test_handle_request_streaming_error_status(
        self,
        stream_request_data: ProxyRequestData,
        stream_proxy_service: ProxyService,
        mock_stream_http_client: AsyncMock,
        mock_stream_response: AsyncMock,
    ) -> None:
        content = [
            'data: {"error": {"message": "Service unavailable", "type": "service_error"}}\n\n'
        ]
        mock_stream_response.content = "".join(content).encode()
        mock_stream_response.status_code = 503

        response = await stream_proxy_service.handle_request(
            stream_request_data,
            endpoint=ProxyEndpoint.CHAT_COMPLETION,
        )
        assert isinstance(response, StreamingResponse)

        with pytest.raises(VendorProxyError, match="Missed completion_id in response"):
            async for _ in response.body_iterator:
                pass
