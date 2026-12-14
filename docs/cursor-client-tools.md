# Cursor subscription and client tools

The OpenAI-compatible `/api/ai-proxy/chat/completions` endpoint supports
client-supplied function tools for Cursor subscription models. The client
executes each returned function and sends its result in a follow-up request.
Code Agent does not execute the client's function. An isolated, per-request
MCP bridge advertises its schema to Cursor and stops the agent before returning
the call. Cursor's other tools remain restricted. The user needs both LLM and
AI subscriptions permissions, and the model must be enabled by an administrator.

For example, with the separately installed OpenAI Python SDK and a Code Agent
API token in `CLI_AI_API_TOKEN`:

```python
import json
import os

from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:8003/api/ai-proxy",
    api_key=os.environ["CLI_AI_API_TOKEN"],
)
model = "cursor:<enabled-model-id>"
tools = [{"type": "function", "function": {
    "name": "weather",
    "description": "Get the weather for a city.",
    "parameters": {
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
    },
}}]
messages = [{"role": "user", "content": "Use weather for Paris."}]
response = client.chat.completions.create(model=model, messages=messages, tools=tools)
assistant = response.choices[0].message
calls = assistant.tool_calls or []
if calls:
    messages.append({
        "role": "assistant", "content": assistant.content,
        "tool_calls": [call.model_dump(exclude_unset=True) for call in calls],
    })
    for call in calls:
        arguments = json.loads(call.function.arguments)
        # Validate arguments and run your own function here.
        result = {"city": arguments["city"], "weather": "sunny"}
        messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(result)})
    response = client.chat.completions.create(model=model, messages=messages, tools=tools)
    print(response.choices[0].message.content)
else:
    print(assistant.content)
```

`stream=true` emits OpenAI `delta.tool_calls` and finishes with
`finish_reason="tool_calls"`; the follow-up message format is the same. The
adapter currently returns one function call per turn. It supports `auto`,
`none`, `required` and named function choices; if the model fails to make a
required call, the request fails. Strict function schemas (`strict: true`),
multimodal content and sampling controls are not supported for Cursor
subscriptions. Clients must validate function arguments before executing them.
The CLI receives conversation history as structured text in a fresh temporary
workspace on every request; it is not a native OpenAI model endpoint and its
behavior can vary between models and Cursor CLI versions.
# Web search in AI Chat

AI Chat offers an optional web search for Cursor subscriptions. It uses Cursor's
ACP permission flow to allow web searches; file access, commands, fetching web
pages and other tools remain unavailable. Search requests are sent to Cursor's
search provider. This is separate from the client-supplied OpenAI function tools
described below.

