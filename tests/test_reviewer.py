import asyncio
import json
from contextlib import asynccontextmanager

import pytest
from langchain_core.messages import AIMessage
from pydantic import ValidationError

from it_helpdesk import llm
from it_helpdesk.contracts import DomainError
from it_helpdesk.reviewer import ReviewDecision, review_messages, review_procedure
from it_helpdesk.session_evidence import SessionEvidence
from it_helpdesk.source_spans import source_spans


def full_result():
    text = (
        "适用：Windows 11，客户端2.0。\n不得关闭证书校验。\n"
        "1. 查看设备登记状态，刷新一次后重试。\n"
        "2. 已刷新且失败时不重复刷新，记录失败信息并补查服务状态。"
    )
    return {
        "operation": "flow_read",
        "evidence": [
            {
                "evidence_id": "E",
                "source_kind": "manual",
                "source": "synthetic://vpn",
                "content": text,
                "metadata": {
                    "parent_id": "p",
                    "flow_id": "F",
                    "product": "vpn",
                    "os": "Windows 11",
                    "client_version": "2.0",
                    "status": "active",
                },
            }
        ],
        "flows": [
            {
                "flow_id": "F",
                "expected_evidence_ids": ["E"],
                "included_evidence_ids": ["E"],
                "missing_evidence_ids": [],
                "unavailable": {},
                "complete": True,
                "reasons": [],
            }
        ],
        "flow_entries": [{"flow_id": "F"}],
        "bridge": {"index_version": "v1", "filters": {}},
    }


def candidate(action="请记录失败信息并补查VPN服务状态。"):
    return llm.Answer(
        answer="你已刷新失败，先不要重复刷新；不要关闭证书校验。",
        evidence_ids=["E"],
        answer_kind="procedure",
        response_scope="next_step",
        scope_description="已刷新失败后当前下一步，不展开后续全流程",
        procedure_flow_ids=["F"],
        steps=[
            {
                "action": action,
                "evidence_id": "E",
                "source_span_ids": [source_spans(full_result()["evidence"][0], "v1")[-1]["span_id"]],
            }
        ],
        knowledge_conclusion={"status": "evidence_available"},
    )


def reject():
    return {
        "verdict": "revise",
        "issues": [
            {
                "claim": "再次刷新",
                "evidence_ids": ["E"],
                "category": "blocking",
                "severity": "error",
                "kind": "repeated_failed_step",
                "issue": "用户已刷新失败，不能重复。",
                "suggested_task": "改为记录失败信息并补查服务状态。",
            }
        ],
    }


def wire_decision(decision, claims=("C0", "C1")):
    state = (
        "conflict"
        if decision["verdict"] == "revise"
        else "uncertain"
        if decision["verdict"] == "clarify"
        else "supported"
    )
    return {
        "checks": [
            {
                "claim_ref": cid,
                "assessment": "supported" if cid == "C0" else state,
                "source_span_refs": ["P4"],
                "reason": "核对原文与已尝试步骤。",
                "impact": "不重复失败操作。",
                "suggested_task": "保留失败信息。",
            }
            for cid in claims
        ]
    }


def test_review_contract_requires_specific_issues_and_consistent_verdict():
    assert ReviewDecision.model_validate(reject()).issues[0].claim == "再次刷新"
    with pytest.raises(ValidationError):
        ReviewDecision(verdict="approve", issues=reject()["issues"])
    with pytest.raises(ValidationError):
        ReviewDecision(verdict="revise", issues=[])


def test_isolated_context_has_full_source_question_and_provenance_but_no_generator_history():
    session = SessionEvidence()
    session.deliver({"ok": True, "data": full_result()}, "flow_read")
    messages = review_messages(
        "我已经刷新失败",
        candidate(),
        session,
        [{"tool": "get_my_devices", "result": {"is_mock": True}}],
        80000,
    )
    assert len(messages) == 2
    data = json.loads(messages[-1].content)
    assert data["user_original_question"] == "我已经刷新失败"
    assert data["full_read_evidence"][0]["content"] == full_result()["evidence"][0]["content"]
    assert data["full_read_verified"] == {"F": True}
    assert "user confirmation" in data["context_provenance"]
    assert "generator_history" not in data
    with pytest.raises(DomainError, match="REVIEW_CONTEXT_TOO_LARGE"):
        review_messages("问题", candidate(), session, [], 10)


@pytest.mark.parametrize(
    "mode",
    [
        "approve",
        "revise",
        "twice_reject",
        "malformed",
        "recover_malformed",
        "error",
        "budget",
        "disabled",
        "suggestion",
        "context",
        "missing_scope",
    ],
)
async def test_live_ask_review_routing_repair_fallback_and_shared_budget(settings, monkeypatch, mode):
    settings.reviewer_enabled = mode != "disabled"
    settings.reviewer_max_revisions = 1
    generation, reviews, schemas, reviewer_inputs = [], [], [], []

    class Model:
        def bind_tools(self, tools, **kwargs):
            names = [t["function"]["name"] for t in tools]
            schemas.append(names)
            is_review = names == ["submit_review"]

            class Bound:
                async def ainvoke(self, messages):
                    if is_review:
                        reviewer_inputs.append(messages)
                        reviews.append(1)
                        claims = json.loads(messages[-1].content)["claim_catalog"]
                        assert list(claims) == ["C1"]
                        if mode == "error":
                            raise RuntimeError("provider failed")
                        if mode == "malformed" or (mode == "recover_malformed" and len(reviews) == 1):
                            return AIMessage(content="approve")
                        negative = mode == "twice_reject" or (
                            mode in {"revise", "context"} and len(reviews) == 1
                        )
                        decision = reject() if negative else {"verdict": "approve", "issues": []}
                        if mode == "context" and negative:
                            decision["verdict"] = "clarify"
                            decision["issues"][0].update(category="context_needed", kind="missing_condition")
                        if mode == "suggestion":
                            decision["issues"] = [
                                {
                                    **reject()["issues"][0],
                                    "category": "suggestion",
                                    "severity": "warning",
                                    "kind": "other",
                                }
                            ]
                        return AIMessage(
                            content="",
                            tool_calls=[
                                {
                                    "id": "review",
                                    "name": "submit_review",
                                    "args": wire_decision(decision, claims),
                                }
                            ],
                        )
                    generation.append(list(messages))
                    n = len(generation)
                    if n == 1:
                        name, args = "search_knowledge", {"query": "E102"}
                    elif n == 2:
                        name, args = "get_business_flow", {"flow_id": "F", "index_version": "v1"}
                    else:
                        c = candidate(
                            "请再次刷新设备登记。"
                            if mode in {"revise", "twice_reject"} and n == 3
                            else "请记录失败信息并补查VPN服务状态。"
                        )
                        if mode == "missing_scope" and n == 3:
                            c.scope_description = ""
                        name, args = "submit_answer", c.model_dump()
                    return AIMessage(content="", tool_calls=[{"id": str(n), "name": name, "args": args}])

            return Bound()

    @asynccontextmanager
    async def provider(_):
        yield Model()

    monkeypatch.setattr(llm, "provider", provider)

    class Tools:
        schemas = {"search_knowledge": {}, "get_business_flow": {}}

        def model_tools(self):
            return [{"type": "function", "function": {"name": n}} for n in self.schemas]

        async def call(self, name, args):
            data = full_result()
            if name == "search_knowledge":
                data["operation"] = "search"
            return {"ok": True, "data": data}

    limit = 3 if mode == "budget" else 7
    result = await llm.ask(
        settings, Tools(), "我已刷新失败，Windows 11，2.0。", backend="live", max_calls=limit
    )
    assert result["calls_used"] <= limit
    if mode in {"approve", "revise", "suggestion", "context", "missing_scope", "recover_malformed"}:
        assert result["grounding"] == "reviewed_contextual_steps"
        assert result["answer"] == "请记录失败信息并补查VPN服务状态。"
        assert result["steps"][0]["action"]
    elif mode == "disabled":
        assert result["grounding"] == "extractive_steps" and not reviews
        assert result["steps"][0]["action"] is None
    else:
        assert result["grounding"] == "review_fallback_extractive"
        assert result["answer"] == "暂时无法确认适用的下一步。可展开证据核对手册。"
        assert result["evidence"][0]["excerpt"] == full_result()["evidence"][0]["content"]
        assert result["steps"][0]["action"] is None
        assert not result["feedback_steps"]
    if mode == "revise":
        assert len(reviews) == 2
        assert json.loads(generation[-1][-1].content)["error_code"] == "REVIEW_REVISION_REQUIRED"
    if mode == "missing_scope":
        assert len(reviews) == 1 and len(generation) == 4
        assert json.loads(generation[-1][-1].content)["error_code"] == "RESPONSE_SCOPE_REQUIRED"
    if mode == "suggestion":
        assert len(reviews) == 1 and len(generation) == 3
        assert result["reviews"][0]["checks"][0]["assessment"] == "supported"
    if mode == "context":
        assert len(reviews) == 2
        assert json.loads(generation[-1][-1].content)["error_code"] == "REVIEW_CONTEXT_REQUIRED"
    if mode == "twice_reject":
        assert len(reviews) == 2
    if mode == "recover_malformed":
        assert result["calls_used"] == 5 and len(reviews) == 2
        assert "REVIEW_OUTPUT_INVALID" in reviewer_inputs[1][0].content
    for messages in reviewer_inputs:
        assert len(messages) == 2
        assert "我已刷新失败" in messages[-1].content
    assert all(n == ["submit_review"] for n in schemas[1:])


async def test_reviewer_unknown_citations_and_cancellation(settings):
    session = SessionEvidence()
    session.deliver({"ok": True, "data": full_result()}, "flow_read")

    class Model:
        def bind_tools(self, tools, **kwargs):
            assert [t["function"]["name"] for t in tools] == ["submit_review"]
            return self

        async def ainvoke(self, messages):
            d = wire_decision(reject())
            d["checks"][0]["source_span_refs"] = ["invented"]
            return AIMessage(content="", tool_calls=[{"name": "submit_review", "args": d, "id": "r"}])

    with pytest.raises(DomainError, match="REVIEW_SPAN_INVALID"):
        await review_procedure(Model(), llm.CallBudget(1), "问题", candidate(), session, [], settings)

    class Cancelled(Model):
        async def ainvoke(self, messages):
            raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await review_procedure(Cancelled(), llm.CallBudget(1), "问题", candidate(), session, [], settings)


async def test_plain_clarification_skips_review(settings, monkeypatch):
    settings.reviewer_enabled = True

    class Model:
        def bind_tools(self, tools, **kwargs):
            assert "submit_review" not in [t["function"]["name"] for t in tools]
            return self

        async def ainvoke(self, messages):
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "submit_answer",
                        "id": "a",
                        "args": {
                            "answer": "请确认系统版本。",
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

    r = await llm.ask(settings, Tools(), "问题", backend="live", max_calls=1)
    assert r["calls_used"] == 1 and r["reviews"] == []


async def test_review_context_overflow_never_calls_provider(settings):
    settings.reviewer_max_context_chars = 1000
    session = SessionEvidence()
    data = full_result()
    data["evidence"][0]["content"] += "安全约束" * 1000
    session.deliver({"ok": True, "data": data}, "flow_read")

    class Model:
        def bind_tools(self, tools, **kwargs):
            pytest.fail("oversize review must not call provider")

    budget = llm.CallBudget(1)
    value = candidate()
    value.steps[0].source_span_ids = [source_spans(data["evidence"][0], "v1")[0]["span_id"]]
    with pytest.raises(DomainError, match="REVIEW_CONTEXT_TOO_LARGE"):
        await review_procedure(Model(), budget, "问题", value, session, [], settings)
    assert budget.used == 0


def test_bad_quote_cannot_reach_contextual_review_and_action_is_required():
    from it_helpdesk.answer_grounding import validate_and_render

    session = SessionEvidence()
    session.deliver({"ok": True, "data": full_result()}, "flow_read")
    bad = candidate()
    bad.steps[0].source_span_ids = ["invalid"]
    with pytest.raises(DomainError, match="SOURCE_SPAN_INVALID"):
        validate_and_render(bad, session, contextual=True)
    bad = candidate()
    bad.steps[0].action = None
    with pytest.raises(DomainError, match="CONTEXTUAL_ACTION_REQUIRED"):
        validate_and_render(bad, session, contextual=True)
