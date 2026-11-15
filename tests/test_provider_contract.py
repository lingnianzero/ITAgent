import json
from contextlib import asynccontextmanager

import httpx

from it_helpdesk import llm


async def test_actual_langchain_adapter_smoke_with_fake_http(settings, monkeypatch):
    """Exercise installed SDK serialization/parsing without calling an external model."""
    settings.llm_base_url = "https://fake.invalid/v1"
    settings.llm_api_key = "unit-test-key"
    settings.llm_model = "unit-test-model"
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        assert str(request.url).endswith("/chat/completions")
        assert body["max_completion_tokens"] == settings.llm_max_output_tokens
        if "response_format" in body:
            message = {"role": "assistant", "content": '{"value":21}'}
        elif body["messages"][-1]["role"] == "tool":
            assert body["messages"][-1]["tool_call_id"] == "echo-1"
            message = {"role": "assistant", "content": "21"}
        elif "tools" in body and "Use echo" in body["messages"][0]["content"]:
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "echo-1",
                        "type": "function",
                        "function": {"name": "echo", "arguments": '{"value":21}'},
                    }
                ],
            }
        else:
            message = {"role": "assistant", "content": "Hello"}
        return httpx.Response(
            200,
            json={
                "id": "unit-1",
                "object": "chat.completion",
                "created": 1,
                "model": "unit-test-model",
                "choices": [
                    {
                        "index": 0,
                        "message": message,
                        "finish_reason": "tool_calls" if message.get("tool_calls") else "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    real_provider = llm.provider

    @asynccontextmanager
    async def simulated(settings):
        async with real_provider(settings, transport=httpx.MockTransport(handler)) as model:
            yield model

    monkeypatch.setattr(llm, "provider", simulated)
    report = await llm.smoke(settings)
    assert report["status"] == "passed", report
    assert report["calls_used"] == len(requests) == 5
    assert "unit-test-key" not in json.dumps(report)
