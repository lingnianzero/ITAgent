import json
from contextlib import asynccontextmanager

import httpx
import pytest
from langchain_core.messages import AIMessage

from it_helpdesk import llm
from it_helpdesk.contracts import DomainError


class Tools:
    schemas = {"get_my_devices": {}}
    count = 0

    def model_tools(self):
        return []

    async def call(self, name, args):
        self.count += 1
        return {"ok": True, "data": []}


@pytest.mark.parametrize("mixed", [False, True])
async def test_actual_sdk_invalid_json_receives_matching_tool_reply_before_retry(
    settings, monkeypatch, mixed
):
    settings.llm_base_url = "https://fake.invalid/v1"
    settings.llm_api_key = "placeholder"
    settings.llm_model = "test"
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            calls = [
                {
                    "id": "broken",
                    "type": "function",
                    "function": {"name": "submit_answer", "arguments": '{"answer":"cut off'},
                }
            ]
            if mixed:
                calls.append(
                    {
                        "id": "valid",
                        "type": "function",
                        "function": {"name": "get_my_devices", "arguments": "{}"},
                    }
                )
            message = {"role": "assistant", "content": None, "tool_calls": calls}
        else:
            assistant = next(m for m in body["messages"] if m.get("tool_calls"))
            following = body["messages"][body["messages"].index(assistant) + 1 :]
            expected = {c["id"] for c in assistant["tool_calls"]}
            assert {m["tool_call_id"] for m in following if m["role"] == "tool"} == expected
            assert all(m["role"] == "tool" for m in following)
            broken = next(m for m in following if m.get("tool_call_id") == "broken")
            assert json.loads(broken["content"])["error_code"] == "INVALID_TOOL_ARGUMENTS"
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "final",
                        "type": "function",
                        "function": {
                            "name": "submit_answer",
                            "arguments": json.dumps(
                                {
                                    "answer": "请确认系统版本。",
                                    "answer_kind": "clarification",
                                    "knowledge_conclusion": {
                                        "status": "conditions_needed",
                                        "missing_conditions": ["os"],
                                    },
                                }
                            ),
                        },
                    }
                ],
            }
        return httpx.Response(
            200,
            json={
                "id": "x",
                "object": "chat.completion",
                "created": 1,
                "model": "test",
                "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls"}],
            },
        )

    real = llm.provider

    @asynccontextmanager
    async def provider(s):
        async with real(s, transport=httpx.MockTransport(handler)) as model:
            yield model

    monkeypatch.setattr(llm, "provider", provider)
    tools = Tools()
    result = await llm.ask(settings, tools, "问题", backend="live", max_calls=2)
    assert result["calls_used"] == 2 and tools.count == int(mixed)


@pytest.mark.parametrize("missing_id", [True, False])
async def test_missing_or_duplicate_call_ids_fail_locally_instead_of_sending_broken_history(
    settings, monkeypatch, missing_id
):
    class Model:
        def bind_tools(self, *args, **kwargs):
            return self

        async def ainvoke(self, messages):
            invalid = [
                {"id": None if missing_id else "same", "name": "submit_answer", "args": "{", "error": "bad"}
            ]
            if not missing_id:
                invalid.append(dict(invalid[0]))
            return AIMessage(content="", invalid_tool_calls=invalid)

    @asynccontextmanager
    async def provider(_):
        yield Model()

    monkeypatch.setattr(llm, "provider", provider)
    with pytest.raises(DomainError, match="MODEL_TOOL_CALL_ID_INVALID"):
        await llm.ask(settings, Tools(), "问题", backend="live", max_calls=2)
