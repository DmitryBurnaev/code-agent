"""
CLI for interacting with AI models (DeepSeek/OpenAI compatible API)

Configure the endpoint and token with CLI_AI_VENDOR_URL and CLI_AI_API_TOKEN.
"""

import argparse
import httpx
import json
import os
import sys
from typing import Any, Optional, ContextManager

DEFAULT_VENDOR_URL = "https://api.deepseek.com/v1"
DEFAULT_VENDOR = "code-agent"
DEFAULT_MODEL = "deepseek-chat"
VENDOR_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "deepseek": "https://api.deepseek.com/v1",
    "custom": "https://custom-vendor/v1",
    "code-agent": "http://localhost:8003/api/ai-proxy",
}
TEMPERATURE = float(os.getenv("CLI_AI_TEMPERATURE", "0.7"))
MAX_TOKENS = int(os.getenv("CLI_AI_MAX_TOKENS", "1000"))
TIMEOUT = int(os.getenv("CLI_AI_TIMEOUT", "3600"))


def call_ai_model(
    vendor_url: str = DEFAULT_VENDOR_URL,
    model_name: str = DEFAULT_MODEL,
    stream: bool = False,
    prompt: str = "Hello!",
    token: str = "",
    subscription: bool = False,
    messages: Optional[list[dict[str, str]]] = None,
) -> Optional[httpx.Response | ContextManager[httpx.Response]]:
    """
    Sends a request to the AI model. In stream mode, returns a context manager for httpx.Response.
    """
    if not token:
        print("[error] Authorization token is not set (use --token or env 'CLI_AI_API_TOKEN')")
        sys.exit(1)

    url = vendor_url.removesuffix("/") + "/chat/completions"
    print(f"Sending request to {url}")
    headers = {"Authorization": f"Bearer {token}"}
    data = {
        "messages": (
            messages
            if messages is not None
            else [
                {
                    "content": "You are a helpful assistant. Make response in russian",
                    "role": "system",
                },
                {"content": prompt, "role": "user"},
            ]
        ),
        "model": model_name,
        "stream": stream,
    }
    if not subscription:
        data.update(max_tokens=MAX_TOKENS, temperature=TEMPERATURE)
    try:
        if stream:
            return httpx.stream("POST", url, headers=headers, json=data, timeout=TIMEOUT)

        else:
            response = httpx.post(url, headers=headers, json=data, timeout=TIMEOUT)
            return response

    except Exception as exc:
        print(f"Error: {exc}")
        return None


def extract_text_from_response(data: dict[str, Any]) -> str:
    """
    Extracts text content from AI model response (DeepSeek/OpenAI compatible format).
    """
    if "choices" in data:
        choices = data["choices"]
        if choices and "delta" in choices[0]:
            return choices[0]["delta"].get("content", "") or ""

        elif choices and "message" in choices[0]:
            return choices[0]["message"].get("content", "") or ""

    return ""


def process_stream_response(response_cm: ContextManager[httpx.Response]) -> str:
    """
    Processes streaming response (context manager) and returns concatenated text.
    """
    result = []
    with response_cm as r:
        if not r.is_success:
            response_text = ""
            for line in r.iter_lines():
                if not line:
                    continue
                if isinstance(line, bytes):
                    line = line.decode("utf-8")
                response_text += line

            print("[invalid response from AI model]")
            print(f"    status code: {r.status_code} {r.reason_phrase}")
            print(f"    response text: '{response_text}'")
            raise ValueError(f"Invalid response from AI model: {r.status_code} {r.reason_phrase}")

        for index, line in enumerate(r.iter_lines()):
            if not line:
                continue

            if isinstance(line, bytes):
                line = line.decode("utf-8")

            if line.startswith("data:"):
                line = line.removeprefix("data:").strip()

            if not line or line == "[DONE]":
                continue

            try:
                data = json.loads(line)
                if index == 0:
                    print_header(data)

                content = extract_text_from_response(data)
                if content:
                    print(content, end="", flush=True)  # Print chunk to CLI
                    result.append(content)

            except Exception as e:
                print(f"\n[stream parse error]: {e}\n{line}")

    print()  # Newline after stream
    return "".join(result)


def process_full_response(response: httpx.Response) -> str:
    """
    Processes non-streaming response and returns concatenated text.
    """
    if not response.is_success:
        print("[invalid response from AI model]")
        print(f"    status code: {response.status_code} {response.reason_phrase}")
        print(f"    response text: '{response.text}'")
        raise ValueError(
            f"Invalid response from AI model: {response.status_code} {response.reason_phrase}"
        )

    try:
        data = response.json()
        print_header(data)
        content = extract_text_from_response(data)
        if content:
            print(content)
            return content

        else:
            print("[no content found in response]")
            return ""

    except Exception as e:
        print(f"[parse error]: {e}\n{response.text}")
        return ""


def print_header(data: dict[str, Any]) -> None:
    print("==== AI response ====")
    print(f"[completion ID]: {data.get('id')}")
    print("====")


def main() -> None:
    """
    Main function for CLI.
    """
    parser = argparse.ArgumentParser(
        description="CLI for interacting with AI models (DeepSeek/OpenAI compatible API)"
    )
    parser.add_argument("--vendor", help="AI vendor (deepseek, ...)")
    parser.add_argument(
        "--vendor-url",
        default=os.environ.get("CLI_AI_VENDOR_URL"),
        help="API base URL (or CLI_AI_VENDOR_URL)",
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("CLI_AI_MODEL", DEFAULT_MODEL),
        help="Model name (or CLI_AI_MODEL)",
    )
    parser.add_argument(
        "--token", default=None, help="Authorization token (or environment variable)"
    )
    parser.add_argument("--stream", action="store_true", help="Stream mode")
    parser.add_argument("--subscription", action="store_true", help="Send a text-only request")
    parser.add_argument("--interactive", action="store_true", help="Chat until /exit or EOF")
    parser.add_argument("--prompt", default=None, help="Prompt text")
    args = parser.parse_args()

    token = args.token or os.environ.get("CLI_AI_API_TOKEN", "")
    vendor = args.vendor or DEFAULT_VENDOR
    vendor_url = args.vendor_url
    if not vendor_url:
        if not vendor:
            print("[error] Either --vendor or --vendor-url must be provided")
            sys.exit(1)

        vendor_url = VENDOR_URLS.get(vendor)
        if not vendor_url:
            print(f"[error] Unknown vendor: {vendor}")
            sys.exit(1)

    model_name = args.model or DEFAULT_MODEL

    history: list[dict[str, str]] = []
    prompt = args.prompt
    while True:
        if prompt is None:
            if not args.interactive:
                prompt = "Hello!"
            else:
                try:
                    prompt = input("You: ").strip()
                except EOFError:
                    print()
                    break
                if prompt in {"/exit", "/quit"}:
                    break
                if not prompt:
                    prompt = None
                    continue
        messages = [*history, {"role": "user", "content": prompt}]
        try:
            response = call_ai_model(
                vendor_url=vendor_url,
                model_name=model_name,
                stream=args.stream,
                prompt=prompt,
                token=token,
                subscription=args.subscription or model_name.startswith("cursor:"),
                messages=messages,
            )
            if response is None:
                raise ValueError("No response from AI model")
            answer = (
                process_full_response(response)
                if isinstance(response, httpx.Response)
                else process_stream_response(response)
            )
        except Exception as exc:
            print(f"[processing error]: {exc}")
            sys.exit(1)
        if not args.interactive:
            break
        history = [*messages, {"role": "assistant", "content": answer}]
        prompt = None


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("[interrupted]")
        sys.exit(1)
