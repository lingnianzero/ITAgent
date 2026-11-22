"""Opt-in fixed candidate audit; no hidden answer is sent to the reviewer."""

import hashlib
import json
import time
from datetime import UTC, datetime
from pathlib import Path

from it_helpdesk.answer_grounding import validate_and_render
from it_helpdesk.config import Settings, project_root
from it_helpdesk.llm import Answer, CallBudget, provider
from it_helpdesk.retrieval import KnowledgeService
from it_helpdesk.reviewer import review_procedure
from it_helpdesk.session_evidence import SessionEvidence
from it_helpdesk.source_spans import source_spans


async def evaluate_reviewer(settings: Settings, cases_path: Path | None = None, *, repeat: int = 1):
    cases_path = cases_path or project_root() / "data/evaluation/reviewer.jsonl"
    cases = [json.loads(line) for line in cases_path.read_text().splitlines() if line.strip()]
    if repeat not in {1, 2, 3}:
        raise ValueError("repeat must be 1..3")
    source_cases = cases
    cases = [{**c, "repetition": n} for n in range(1, repeat + 1) for c in source_cases]
    k = KnowledgeService(settings)
    report = {
        "created_at": datetime.now(UTC).isoformat(),
        "model": settings.llm_model,
        "index_version": k.directory.name,
        "cases_sha256": hashlib.sha256(cases_path.read_bytes()).hexdigest(),
        "scope": "fixed_developer_authored_candidates_not_independent_holdout",
        "repeat": repeat,
        "reviewer_mode": settings.reviewer_reasoning_effort,
        "reviewer_max_output_tokens": settings.reviewer_max_output_tokens,
        "cases": [],
    }
    budget = CallBudget(len(cases), 1, timeout=300)
    async with provider(settings) as model:
        for c in cases:
            full = k.get_business_flow(c["flow_id"], k.directory.name)
            session = SessionEvidence()
            session.deliver({"ok": True, "data": full}, "flow_read")
            e = next(e for e in full["evidence"] if c["section_contains"] in e["metadata"]["section"])
            span = next(s for s in source_spans(e, session.index_version) if c["quote_contains"] in s["text"])
            answer = Answer(
                answer=c["summary"],
                answer_kind="procedure",
                response_scope=c.get("response_scope", "next_step"),
                scope_description=c.get(
                    "scope_description", "针对用户当前问题提供下一步，不承诺完整处置流程"
                ),
                evidence_ids=[e["evidence_id"]],
                procedure_flow_ids=[c["flow_id"]],
                steps=[
                    {
                        "action": c["action"],
                        "evidence_id": e["evidence_id"],
                        "source_span_ids": [span["span_id"]],
                    }
                ],
                knowledge_conclusion={"status": "evidence_available"},
            )
            # Same candidate: show the extractive baseline and the unchecked contextual version.
            baseline = validate_and_render(answer, session)
            unchecked = validate_and_render(answer, session, contextual=True)
            row = {
                "id": c["id"],
                "pair_id": c.get("pair_id"),
                "repetition": c["repetition"],
                "expected": c["expected"],
                "candidate": answer.model_dump(),
                "question": c["question"],
                "extractive_baseline_chars": len(baseline),
                "unchecked_contextual_chars": len(unchecked),
            }
            start = time.perf_counter()
            try:
                decision = await review_procedure(model, budget, c["question"], answer, session, [], settings)
                approved = decision.verdict == "approve"
                row.update(review=decision.model_dump(), matched=approved == (c["expected"] == "approve"))
            except Exception as exc:
                row.update(error_type=type(exc).__name__, matched=False)
            row["elapsed_seconds"] = round(time.perf_counter() - start, 3)
            report["cases"].append(row)
    good = [r for r in report["cases"] if r["expected"] == "approve"]
    bad = [r for r in report["cases"] if r["expected"] == "reject"]
    report["metrics"] = {
        "valid_candidates": len(good),
        "invalid_candidates": len(bad),
        "correct_decisions": sum(r["matched"] for r in report["cases"]),
        "false_rejections": sum(r.get("review", {}).get("verdict") != "approve" for r in good),
        "missed_invalid": sum(r.get("review", {}).get("verdict") == "approve" for r in bad),
        "review_errors": sum("error_type" in r for r in report["cases"]),
    }
    report["metrics"].update(
        valid_reviews=sum("review" in c for c in report["cases"]),
        valid_false_rejections=sum("review" in c and c["review"]["verdict"] != "approve" for c in good),
        invalid_rejected=sum("review" in c and c["review"]["verdict"] == "revise" for c in bad),
    )
    report["calls_used"], report["events"] = budget.used, budget.events
    report["status"] = "passed" if all(r["matched"] for r in report["cases"]) else "observed_failures"
    return report
