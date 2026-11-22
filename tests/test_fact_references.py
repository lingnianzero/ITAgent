import json
from contextlib import asynccontextmanager

import pytest
from langchain_core.messages import AIMessage
from pydantic import ValidationError

from it_helpdesk import llm
from it_helpdesk.facts import FactLedger, FactReferenceError, fact_catalog, resolve_fact_refs


def ref(ledger, field):
    return next(r["fact_ref"] for r in fact_catalog(ledger) if r["field"] == field)


def test_model_schema_only_references_facts_and_does_not_accept_copied_values():
    schema = llm.Answer.model_json_schema()
    assert "facts" not in schema["properties"]
    assert "fact_refs" in schema["properties"] and "clarification_fields" in schema["properties"]
    with pytest.raises(ValidationError):
        llm.Answer(answer="test", facts=[])
    assert "FactValue" not in json.dumps(schema)


def test_catalog_stable_unknowns_visible_and_observations_issue_new_identifiers():
    ledger = FactLedger("Windows 11，新设备E102")
    first = fact_catalog(ledger)
    assert fact_catalog(ledger) == first
    old = ref(ledger, "device_id")
    assert next(r for r in first if r["field"] == "device_id")["value"] is None
    assert resolve_fact_refs(ledger, [old])[0]["status"] == "unknown"
    ledger.observe("get_my_devices", {"ok": True, "data": [{"device_id": "alice-laptop", "os": "macOS"}]})
    assert ref(ledger, "device_id") != old
    assert next(r for r in fact_catalog(ledger) if r["field"] == "os")["status"] == "conflicting"
    with pytest.raises(FactReferenceError, match="FACT_REF_INVALID"):
        resolve_fact_refs(ledger, [old])
    assert (
        resolve_fact_refs(ledger, [ref(ledger, "device_id")], require_resolved=True)[0]["status"]
        == "tool_observed"
    )


@pytest.mark.parametrize("field", ["device_id", "error_code"])
def test_unknown_dependency_fails_with_precise_field_and_catalog(field):
    ledger = FactLedger("新设备E102")
    with pytest.raises(FactReferenceError) as err:
        resolve_fact_refs(
            ledger, [ref(ledger, field)], require_resolved=True, path="steps.0.required_fact_refs"
        )
    assert err.value.detail["path"] == "steps.0.required_fact_refs.0"
    assert field in err.value.detail["message"]
    assert err.value.detail["allowed_fact_refs"]


def test_unknown_ids_duplicates_and_conflicting_dependencies_rejected():
    ledger = FactLedger("Windows 11和macOS")
    with pytest.raises(FactReferenceError):
        resolve_fact_refs(ledger, ["invented"])
    value = ref(ledger, "os")
    with pytest.raises(FactReferenceError, match="FACT_REF_DUPLICATE"):
        resolve_fact_refs(ledger, [value, value])
    with pytest.raises(FactReferenceError, match="FACT_REQUIREMENT_UNRESOLVED"):
        resolve_fact_refs(ledger, [value], require_resolved=True)


@pytest.mark.parametrize("error_mode", ["legacy", "invented"])
async def test_real_ask_supplies_catalog_and_actionable_error_without_refilling_sources(
    settings, monkeypatch, error_mode
):
    count = 0

    class Model:
        def bind_tools(self, *args, **kwargs):
            return self

        async def ainvoke(self, messages):
            nonlocal count
            count += 1
            catalog_message = next(m for m in messages if m.type == "system" and "程序事实账本" in m.content)
            catalog = json.loads(catalog_message.content.split("：", 1)[1])
            osref = next(r["fact_ref"] for r in catalog if r["field"] == "os")
            if count == 2:
                feedback = json.loads(messages[-1].content)
                if error_mode == "legacy":
                    assert feedback["error_code"] == "ANSWER_SCHEMA_INVALID"
                    assert feedback["fields"][0]["path"] == "facts"
                else:
                    assert feedback["field_error"]["path"] == "fact_refs.0"
                    assert osref in feedback["field_error"]["allowed_fact_refs"]
            args = {
                "answer": "设备编号未知，请提供明确编号。",
                "answer_kind": "clarification",
                "knowledge_conclusion": {"status": "conditions_needed", "missing_conditions": ["os"]},
                "fact_refs": [osref],
                "clarification_fields": ["device_id"],
            }
            if count == 1:
                if error_mode == "legacy":
                    args["facts"] = [{"source": "用户消息"}]
                else:
                    args["fact_refs"] = ["invented"]
            return AIMessage(
                content="", tool_calls=[{"name": "submit_answer", "id": str(count), "args": args}]
            )

    @asynccontextmanager
    async def provider(_):
        yield Model()

    monkeypatch.setattr(llm, "provider", provider)

    class Tools:
        def model_tools(self):
            return []

    r = await llm.ask(settings, Tools(), "Windows 11，新设备E102", backend="live", max_calls=2)
    assert r["calls_used"] == 2 and r["clarification_fields"] == ["device_id"]
    assert r["fact_refs"]
