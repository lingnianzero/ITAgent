import json

import pytest
from pydantic import ValidationError

from it_helpdesk.contracts import DomainError
from it_helpdesk.review_checks import ReviewChecks, resolve_checks
from it_helpdesk.review_contract import ReviewFindings, resolve_findings
from it_helpdesk.reviewer_reliability import summarize

CLAIMS = {"C0": "说明", "C1": "动作"}
EVIDENCE = {"E1": "real-id"}
SPANS = {"P1": {"evidence_ref": "E1", "text": "不得释放他人许可证。"}}


def checks(status="supported"):
    return {
        "checks": [
            {
                "claim_ref": cid,
                "assessment": status if cid == "C1" else "supported",
                "source_span_refs": ["P1"],
                "reason": "与原文对照。",
                "impact": "影响当前操作。",
                "suggested_task": "保持或修改。",
            }
            for cid in CLAIMS
        ]
    }


@pytest.mark.parametrize(
    "state,verdict", [("supported", "approve"), ("conflict", "revise"), ("uncertain", "clarify")]
)
def test_every_claim_has_explicit_three_state_decision_and_parent_is_program_owned(state, verdict):
    raw = checks(state)
    result = resolve_checks(raw, CLAIMS, EVIDENCE, SPANS)
    assert result["verdict"] == verdict
    assert result["checks"][1]["evidence_ids"] == ["real-id"]
    assert result["checks"][1]["source_passages"][0]["text"] == "不得释放他人许可证。"
    assert "evidence_refs" not in ReviewChecks.model_json_schema()["$defs"]["ClaimCheck"]["properties"]
    assert "verdict" not in ReviewChecks.model_json_schema()["properties"]


@pytest.mark.parametrize("mode", ["missing", "duplicate", "unknown", "empty"])
def test_empty_list_missing_duplicate_or_invented_claims_cannot_be_approval(mode):
    raw = checks()
    if mode == "missing":
        raw["checks"].pop()
    elif mode == "duplicate":
        raw["checks"][1]["claim_ref"] = "C0"
    elif mode == "unknown":
        raw["checks"][1]["claim_ref"] = "C9"
    else:
        raw["checks"] = []
    with pytest.raises((DomainError, ValidationError)):
        resolve_checks(raw, CLAIMS, EVIDENCE, SPANS)


def test_source_refs_required_and_invalid_refs_or_extra_wire_ids_rejected():
    raw = checks()
    raw["checks"][0]["source_span_refs"] = []
    with pytest.raises(ValidationError):
        resolve_checks(raw, CLAIMS, EVIDENCE, SPANS)
    raw = checks()
    raw["checks"][0]["source_span_refs"] = ["invented"]
    with pytest.raises(DomainError, match="REVIEW_SPAN_INVALID"):
        resolve_checks(raw, CLAIMS, EVIDENCE, SPANS)
    raw = checks()
    raw["checks"][0]["evidence_refs"] = ["E1"]
    with pytest.raises(ValidationError):
        resolve_checks(raw, CLAIMS, EVIDENCE, SPANS)
    raw = checks("uncertain")
    raw["checks"][1]["source_span_refs"] = []
    assert resolve_checks(raw, CLAIMS, EVIDENCE, SPANS)["verdict"] == "clarify"


def test_claim_conflict_has_priority_over_uncertainty():
    raw = checks("conflict")
    raw["checks"][0]["assessment"] = "uncertain"
    assert resolve_checks(raw, CLAIMS, EVIDENCE, SPANS)["verdict"] == "revise"


def test_metrics_separate_errors_false_rejections_and_missed_conflicts():
    rows = []
    for n, (expected, status, verdict) in enumerate(
        [
            ("approve", "failed", None),
            ("approve", "completed", "revise"),
            ("revise", "completed", "approve"),
            ("clarify", "completed", "clarify"),
        ]
    ):
        rows.append(
            {
                "arm": "current",
                "length_group": "short",
                "status": status,
                "expected_verdict": expected,
                "elapsed_seconds": 1,
                "review": {"verdict": verdict},
                "verdict_match": verdict == expected,
                "expected_claims": {"C1": "supported"},
                "claim_matches": 0,
            }
        )
    s = summarize(rows)["current"]["all"]
    assert s["correct_candidate_errors"] == 1 and s["false_rejections"] == 1
    assert s["missed_conflicts_approved"] == 1 and s["uncertain_clarified"] == 1


def test_baseline_snapshot_schema_preserved_and_no_labels_in_model_builder(settings):
    from it_helpdesk.config import project_root
    from it_helpdesk.retrieval import KnowledgeService, build_index
    from it_helpdesk.reviewer_reliability import build_case

    root = project_root()
    baseline = json.loads((root / "data/evaluation/reviewer-baseline-contract.json").read_text())
    assert baseline["output_schema"] == ReviewFindings.model_json_schema()
    cases = [
        json.loads(line)
        for line in (root / "data/evaluation/reviewer-reliability.jsonl").read_text().splitlines()
    ]
    build_index(settings)
    k = KnowledgeService(settings)
    sizes = {}
    for c in cases:
        system, payload, maps = build_case(k, c)
        assert not {"expected_claims", "expected_verdict", "rationale", "pair_id"} & set(payload)
        assert len(maps[0]) == len(c["expected_claims"])
        assert len(payload["full_read_evidence"]) == sum(
            len(k.flow_reader().units[fid]["evidence_ids"]) for fid in c["flow_ids"]
        )
        sizes[c["length_group"]] = len(json.dumps(payload, ensure_ascii=False))
    assert sizes["short"] < sizes["medium"] < sizes["long"]


def test_baseline_ref_mismatch_would_fail_but_single_new_span_avoids_cross_field_conflict():
    old = {
        "issues": [
            {
                "category": "blocking",
                "claim_ref": "C1",
                "evidence_refs": ["E2"],
                "conflict_span_refs": ["P1"],
                "kind": "unsupported",
                "reason": "冲突",
                "impact": "影响",
                "suggested_task": "改",
            }
        ]
    }
    with pytest.raises(DomainError, match="REVIEW_SPAN_SOURCE_MISMATCH"):
        resolve_findings(old, CLAIMS, {"E1": "real-id", "E2": "other"}, SPANS)
    assert resolve_checks(checks("conflict"), CLAIMS, EVIDENCE, SPANS)["issues"][0]["evidence_ids"] == [
        "real-id"
    ]


async def test_empty_per_claim_review_cannot_pass_and_invalid_raw_output_is_saved(settings):
    from langchain_core.messages import AIMessage

    from it_helpdesk.llm import Answer, CallBudget
    from it_helpdesk.reviewer import review_procedure
    from it_helpdesk.session_evidence import SessionEvidence

    session = SessionEvidence()
    session.deliver(
        {
            "ok": True,
            "data": {
                "evidence": [
                    {
                        "evidence_id": "E",
                        "content": "不得重复刷新。",
                        "source_kind": "manual",
                        "metadata": {"flow_id": "F"},
                    }
                ],
                "bridge": {"index_version": "v1"},
            },
        }
    )
    answer = Answer(answer="说明", procedure_flow_ids=["F"])

    class Model:
        def bind_tools(self, tools, **kwargs):
            assert "checks" in tools[0]["function"]["parameters"]["properties"]
            assert "issues" not in tools[0]["function"]["parameters"]["properties"]
            return self

        async def ainvoke(self, messages):
            return AIMessage(
                content="", tool_calls=[{"name": "submit_review", "id": "x", "args": {"checks": []}}]
            )

    with pytest.raises(ValidationError):
        await review_procedure(Model(), CallBudget(1), "问题", answer, session, [], settings)
    path = settings.app_data_dir / "reviewer-invalid-outputs.jsonl"
    raw = json.loads(path.read_text().splitlines()[0])
    assert raw["tool_calls"][0]["args"] == {"checks": []}
    assert "reasoning_content" not in raw and "api_key" not in raw
