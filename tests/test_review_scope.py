import copy
import json

import pytest
from pydantic import ValidationError

from it_helpdesk.llm import Answer
from it_helpdesk.reviewer import ReviewDecision, review_messages
from it_helpdesk.session_evidence import SessionEvidence
from it_helpdesk.source_spans import source_spans


def issue(category="suggestion", kind="other", severity="warning"):
    return dict(
        category=category,
        kind=kind,
        severity=severity,
        claim="当前建议",
        evidence_ids=["E"],
        issue="可补充一句说明",
        suggested_task="可选补充，不要求扩写",
    )


@pytest.mark.parametrize("scope", ["judgment", "next_step", "full_procedure", "explanation", "clarification"])
def test_answer_scope_is_explicit_and_validated(scope):
    a = Answer(answer="答复", response_scope=scope, scope_description="用户当前问题范围")
    assert a.response_scope == scope
    with pytest.raises(ValidationError):
        Answer(answer="答复", response_scope="unlimited")


@pytest.mark.parametrize(
    "category,verdict", [("suggestion", "approve"), ("blocking", "revise"), ("context_needed", "clarify")]
)
def test_categories_control_routing_not_severity(category, verdict):
    assert ReviewDecision(verdict=verdict, issues=[issue(category)]).verdict == verdict
    wrong = "revise" if verdict != "revise" else "approve"
    with pytest.raises(ValidationError):
        ReviewDecision(verdict=wrong, issues=[issue(category)])


@pytest.mark.parametrize("kind", ["unsupported", "applicability", "repeated_failed_step", "false_execution"])
def test_category_controls_routing_not_issue_type_alone(kind):
    # A type name does not establish impact; semantic justification remains reviewer-owned.
    assert ReviewDecision(verdict="approve", issues=[issue(kind=kind)]).verdict == "approve"
    assert ReviewDecision(verdict="revise", issues=[issue("blocking", kind)]).verdict == "revise"


def test_mixed_categories_and_error_severity_cannot_be_approved():
    assert ReviewDecision(verdict="revise", issues=[issue("blocking"), issue("context_needed")])
    with pytest.raises(ValidationError):
        ReviewDecision(verdict="approve", issues=[issue(severity="error")])
    assert ReviewDecision(verdict="approve", issues=[])


def test_declared_scope_is_not_authority_and_full_flow_evidence_is_still_delivered():
    cache = SessionEvidence()
    records = [
        {
            "evidence_id": eid,
            "content": text,
            "source_kind": "manual",
            "metadata": {
                "flow_id": "F",
                "parent_id": "P",
                "product": "vpn",
                "os": None,
                "client_version": None,
                "status": "active",
            },
        }
        for eid, text in [("E", "当前步骤：记录失败。"), ("OTHER", "后续流程：经授权升级。")]
    ]
    cache.deliver({"ok": True, "data": {"evidence": records, "bridge": {"index_version": "v1"}}})
    before = copy.deepcopy(cache.records)
    a = Answer(
        answer="下一步",
        response_scope="next_step",
        scope_description="仅当前一步",
        procedure_flow_ids=["F"],
        evidence_ids=["E"],
        steps=[{"evidence_id": "E", "source_span_ids": [source_spans(records[0], "v1")[0]["span_id"]]}],
    )
    msgs = review_messages("用户实际要求完整流程", a, cache, [], 80000)
    payload = json.loads(msgs[-1].content)
    assert payload["scope_contract"]["declared_scope"] == "next_step"
    assert "Cross-check" in payload["scope_contract"]["authority"]
    assert payload["user_original_question"] == "用户实际要求完整流程"
    assert {e["evidence_id"] for e in payload["full_read_evidence"]} == {"E", "OTHER"}
    assert cache.records == before
    assert "full_procedure" in msgs[0].content
