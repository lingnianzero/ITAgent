import json
from contextlib import asynccontextmanager

import pytest
from langchain_core.messages import AIMessage
from pydantic import ValidationError

from it_helpdesk import llm
from it_helpdesk.contracts import DomainError
from it_helpdesk.facts import FactLedger, FactValue


def fact(field, value, status="user_confirmed", source="user_message"):
    return FactValue(field=field, value=value, status=status, source=source)


@pytest.mark.parametrize("status", ["unknown", "conflicting"])
def test_unresolved_facts_have_no_resolved_value(status):
    with pytest.raises(ValidationError):
        fact("device_id", "E102", status, None)
    assert fact("device_id", None, status, None).value is None


def test_explicit_error_code_does_not_establish_device_and_ambiguous_text_is_unknown():
    ledger = FactLedger("Windows 11、VPN客户端2.0，新设备报错E102。")
    assert ledger.user["error_code"] == {"E102"}
    assert not ledger.user["device_id"]
    assert next(r for r in ledger.state() if r["field"] == "device_id")["status"] == "unknown"
    ambiguous = FactLedger("Windows 11、VPN客户端2.0，新设备E102。")
    assert not ambiguous.user["device_id"] and not ambiguous.user["error_code"]
    with pytest.raises(DomainError, match="FACT_SOURCE_NOT_CONFIRMED"):
        ambiguous.validate([fact("device_id", "E102")])
    assert ledger.validate([fact("error_code", "E102")])


def test_explicit_device_assignment_is_allowed_without_error_code_assumption():
    ledger = FactLedger("设备编号为E102，错误码为E201。")
    ledger.validate([fact("device_id", "E102"), fact("error_code", "E201")], "设备标识E102，报错E201。")
    with pytest.raises(DomainError):
        ledger.validate([fact("device_id", "E201")])


def test_model_assertion_cannot_fake_user_or_tool_or_handbook_fact():
    ledger = FactLedger("请参考标题E102手册。")
    for value in [
        fact("error_code", "E102"),
        fact("device_id", "alice-laptop", "tool_observed", "get_my_devices"),
        fact("device_id", "E102", "knowledge_assertion", "manual:example"),
    ]:
        with pytest.raises(DomainError):
            ledger.validate([value])
    with pytest.raises(ValidationError):
        fact("os", "Windows 11", source=None)


def test_tool_values_stay_observed_and_conflicting_sources_do_not_get_auto_resolved():
    ledger = FactLedger("Windows 11，设备编号是alice-laptop。")
    ledger.observe(
        "get_my_devices",
        {"ok": True, "data": [{"device_id": "alice-laptop", "os": "macOS", "vpn_version": "2.0"}]},
    )
    os_state = next(r for r in ledger.state() if r["field"] == "os")
    assert os_state["status"] == "conflicting" and os_state["value"] is None
    with pytest.raises(DomainError, match="FACT_CONFLICT"):
        ledger.validate([fact("os", "Windows 11")])
    ledger.validate([fact("os", None, "conflicting", None)])
    with pytest.raises(DomainError, match="FACT_SOURCE_NOT_CONFIRMED"):
        ledger.validate([fact("client_version", "2.0")])
    ledger.validate([fact("client_version", "2.0", "tool_observed", "get_my_devices")])


@pytest.mark.parametrize(
    "text",
    [
        "设备标识（须为当前可访问设备 E102）",
        "复核设备确为E102。",
        "设备编号：E102。",
    ],
)
def test_known_prose_regression_blocked_even_if_model_omits_structured_facts(text):
    with pytest.raises(DomainError, match="FACT_DEVICE_ID_UNSUPPORTED"):
        FactLedger("新设备E102").validate([], text)


def test_correct_error_description_and_failed_observation_do_not_invent_values():
    ledger = FactLedger("新设备报错E102。")
    ledger.validate([], "新设备报错E102，设备标识未知。")
    ledger.validate([], "打开设备登记页面（E102 排障）。")
    ledger.observe("get_my_devices", {"ok": False, "data": [{"device_id": "E102"}]})
    assert not ledger.observations


async def test_live_answer_rejects_invented_device_and_reviewer_receives_fact_state(settings, monkeypatch):
    calls = 0

    class Model:
        def bind_tools(self, *args, **kwargs):
            return self

        async def ainvoke(self, messages):
            nonlocal calls
            calls += 1
            if calls == 2:
                assert json.loads(messages[-1].content)["error_code"] == "FACT_DEVICE_ID_UNSUPPORTED"
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "submit_answer",
                        "id": str(calls),
                        "args": {
                            "answer": "设备标识E102。" if calls == 1 else "设备标识未知，请提供明确编号。",
                            "answer_kind": "clarification",
                            "knowledge_conclusion": {
                                "status": "conditions_needed",
                                "missing_conditions": ["os"],
                            },
                        },
                    }
                ],
            )

    @asynccontextmanager
    async def provider(_):
        yield Model()

    monkeypatch.setattr(llm, "provider", provider)

    class Tools:
        def model_tools(self):
            return []

    r = await llm.ask(settings, Tools(), "新设备E102", backend="live", max_calls=2)
    assert r["calls_used"] == 2
    assert next(x for x in r["fact_state"] if x["field"] == "device_id")["value"] is None


def test_reviewer_gets_application_fact_state_separately_from_candidate():
    from it_helpdesk.reviewer import review_messages
    from it_helpdesk.session_evidence import SessionEvidence

    session = SessionEvidence()
    session.fact_ledger = FactLedger("新设备E102")
    messages = review_messages("新设备E102", llm.Answer(answer="说明"), session, [], 80000)
    payload = json.loads(messages[-1].content)
    assert (
        next(x for x in payload["application_fact_state"] if x["field"] == "device_id")["status"] == "unknown"
    )
    assert "具体值归属" in messages[0].content


def test_duplicate_fields_do_not_override_unknown_and_attempted_steps_need_exact_user_source():
    ledger = FactLedger("已经刷新两次仍失败")
    with pytest.raises(DomainError, match="FACT_DUPLICATE_FIELD"):
        ledger.validate([fact("device_id", None, "unknown", None), fact("device_id", "E102")])
    ledger.validate([fact("attempted_step", "刷新两次")])
    with pytest.raises(DomainError, match="FACT_SOURCE_NOT_CONFIRMED"):
        ledger.validate([fact("attempted_step", "已重装客户端")])
