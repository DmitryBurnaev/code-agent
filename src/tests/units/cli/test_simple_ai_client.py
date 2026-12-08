import typing
from typing import Any, Iterator, Optional, ContextManager
from unittest.mock import patch

import httpx
import pytest
from httpx import Response

from src.modules.cli import simple_ai_client

# Mock response for non-streaming mode
type default_json_type = dict[str, Any]


class MockResponse:
    def __init__(self, json_data: default_json_type, is_success: bool = True) -> None:
        self._json = json_data
        self.text: str = str(json_data)
        self.is_success = is_success

    def json(self) -> default_json_type:
        return self._json


# Mock response for streaming mode
class MockStreamResponse:
    def __init__(self, lines: list[bytes], is_success: bool = True) -> None:
        self._lines = lines
        self.is_success = is_success

    def __enter__(self) -> "MockStreamResponse":
        return self

    def __exit__(
        self, exc_type: Optional[type[BaseException]], exc_val: Optional[BaseException], exc_tb: Any
    ) -> None:
        pass

    def iter_lines(self) -> Iterator[bytes]:
        for line in self._lines:
            yield line


def test_extract_text_from_response_stream() -> None:
    data = {"choices": [{"delta": {"content": "Привет, "}}]}
    assert simple_ai_client.extract_text_from_response(data) == "Привет, "


def test_extract_text_from_response_full() -> None:
    data = {"choices": [{"message": {"content": "Полный ответ."}}]}
    assert simple_ai_client.extract_text_from_response(data) == "Полный ответ."


def test_process_full_response_prints_content(capsys: Any) -> None:
    resp = MockResponse({"choices": [{"message": {"content": "Answer!"}}]})
    out = simple_ai_client.process_full_response(typing.cast(Response, resp))
    captured = capsys.readouterr()
    assert "Answer!" in captured.out
    assert out == "Answer!"


def test_process_stream_response_prints_content(capsys: Any) -> None:
    lines = [
        b'data: {"choices": [{"delta": {"content": "chunk1 "}}]}',
        b'data: {"choices": [{"delta": {"content": "chunk2!"}}]}',
        b"data: [DONE]",
    ]
    resp = MockStreamResponse(lines)
    out = simple_ai_client.process_stream_response(typing.cast(ContextManager[Response], resp))
    captured = capsys.readouterr()
    assert "chunk1 chunk2!" in captured.out
    assert out == "chunk1 chunk2!"


def test_interactive_cursor_stream_keeps_history_and_uses_environment(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    requests: list[dict[str, Any]] = []

    def stream(method: str, url: str, **kwargs: Any) -> MockStreamResponse:
        assert method == "POST"
        assert url == "http://example.test/api/ai-proxy/chat/completions"
        assert kwargs["headers"] == {"Authorization": "Bearer test-token"}
        requests.append(kwargs["json"])
        return MockStreamResponse(
            [b'data: {"choices":[{"delta":{"content":"answer"}}]}', b"data: [DONE]"]
        )

    monkeypatch.setenv("CLI_AI_VENDOR_URL", "http://example.test/api/ai-proxy")
    monkeypatch.setenv("CLI_AI_API_TOKEN", "test-token")
    monkeypatch.setenv("CLI_AI_MODEL", "cursor:fixture")
    monkeypatch.setattr("sys.argv", ["client", "--interactive", "--stream"])
    monkeypatch.setattr(httpx, "stream", stream)
    with patch("builtins.input", side_effect=["first", "second", "/exit"]):
        simple_ai_client.main()

    assert len(requests) == 2
    assert requests[0] == {
        "model": "cursor:fixture",
        "stream": True,
        "messages": [{"role": "user", "content": "first"}],
    }
    assert requests[1]["messages"] == [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "answer"},
        {"role": "user", "content": "second"},
    ]
    assert capsys.readouterr().out.count("answer") == 2
