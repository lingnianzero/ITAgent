import json

import httpx
import pytest
from langchain_core.messages import HumanMessage

from it_helpdesk.llm import provider
from it_helpdesk.model_options import output_options


@pytest.mark.parametrize("mode", ["none", "low", "high"])
async def test_deepseek_actual_sdk_request_uses_native_limit_and_reviewer_override(settings, mode):
    settings.llm_base_url = "https://api.deepseek.com"
    settings.llm_model = "deepseek-flash"
    settings.llm_api_key = "contract-test-placeholder"
    settings.reviewer_reasoning_effort = mode
    settings.reviewer_max_output_tokens = 8192
    requests = []

    def handler(request):
        value = json.loads(request.content)
        requests.append(value)
        assert "max_completion_tokens" not in value
        assert "extra_body" not in value
        return httpx.Response(
            200,
            json={
                "id": "test",
                "object": "chat.completion",
                "created": 1,
                "model": "deepseek-flash",
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}
                ],
            },
        )

    async with provider(settings, transport=httpx.MockTransport(handler)) as model:
        await model.ainvoke([HumanMessage("test")])
        await model.bind_tools(
            [
                {
                    "type": "function",
                    "function": {
                        "name": "submit_review",
                        "description": "review",
                        "parameters": {"type": "object", "properties": {}},
                    },
                }
            ],
            **output_options(settings, reviewer=True),
        ).ainvoke([HumanMessage("review")])
    assert requests[0]["max_tokens"] == settings.llm_max_output_tokens
    assert "thinking" not in requests[0]
    assert requests[1]["max_tokens"] == 8192
    assert requests[1]["model"] == requests[0]["model"]
    assert requests[1]["thinking"] == {"type": "disabled" if mode == "none" else "enabled"}
    assert requests[1].get("reasoning_effort") == (None if mode == "none" else mode)


def test_other_provider_preserves_openai_contract(settings):
    settings.llm_base_url = "https://other.invalid/v1"
    assert output_options(settings) == {"max_completion_tokens": 2048}
    assert output_options(settings, reviewer=True) == {"max_completion_tokens": 4096}
