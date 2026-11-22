"""Paid paired baseline/current review evaluation; labels never enter model inputs."""

import asyncio
import hashlib
import json
import statistics
import time
from datetime import UTC, datetime

from langchain_core.messages import HumanMessage, SystemMessage

from it_helpdesk.config import project_root
from it_helpdesk.llm import Answer, CallBudget, provider
from it_helpdesk.model_options import output_options
from it_helpdesk.retrieval import KnowledgeService
from it_helpdesk.review_checks import ReviewChecks, resolve_checks
from it_helpdesk.review_contract import ReviewFindings, resolve_findings
from it_helpdesk.reviewer import ReviewDecision, alias_payload, review_messages
from it_helpdesk.session_evidence import SessionEvidence
from it_helpdesk.source_spans import source_spans


def build_case(knowledge, case):
    session = SessionEvidence()
    for fid in case["flow_ids"]:
        session.deliver(
            {"ok": True, "data": knowledge.get_business_flow(fid, knowledge.directory.name)}, "flow_read"
        )
    records = [r[1] for r in session.records.values()]
    # Anchors are only source entry points, not expected truth labels.
    preferred = (
        "不要求反复刷新"
        if case["length_group"] == "long"
        else "提示数量不足"
        if case["length_group"] == "medium"
        else "避免反复建议同一步骤"
    )
    anchor = next(r for r in records if preferred in r["content"])
    span = next(s for s in source_spans(anchor, session.index_version) if preferred in s["text"])
    answer = Answer(
        answer=case["summary"],
        answer_kind="procedure",
        response_scope=case["response_scope"],
        scope_description=case["scope_description"],
        evidence_ids=[anchor["evidence_id"]],
        procedure_flow_ids=case["flow_ids"],
        steps=[
            {"action": a, "evidence_id": anchor["evidence_id"], "source_span_ids": [span["span_id"]]}
            for a in case["actions"]
        ],
        knowledge_conclusion={"status": "evidence_available"},
    )
    messages = review_messages(case["question"], answer, session, case["observations"], 80000)
    payload, maps = alias_payload(json.loads(messages[-1].content), session.index_version)
    return messages[0].content, payload, maps


def summarize(trials):
    result = {}
    for arm in ("baseline", "current"):
        result[arm] = {}
        for group in ("all", "short", "medium", "long"):
            rows = [r for r in trials if r["arm"] == arm and (group == "all" or r["length_group"] == group)]
            if not rows:
                continue
            valid = [r for r in rows if r["status"] == "completed"]
            good = [r for r in rows if r["expected_verdict"] == "approve"]
            bad = [r for r in rows if r["expected_verdict"] == "revise"]
            unknown = [r for r in rows if r["expected_verdict"] == "clarify"]
            times = [r["elapsed_seconds"] for r in rows]
            result[arm][group] = {
                "attempts": len(rows),
                "valid_reviews": len(valid),
                "schema_valid": sum(r.get("schema_valid", False) for r in rows),
                "correct_end_to_end": sum(r.get("verdict_match", False) for r in rows),
                "verdict_matches_among_valid": sum(r.get("verdict_match", False) for r in valid),
                "correct_candidate_trials": len(good),
                "false_rejections": sum(
                    r["status"] == "completed" and r["review"]["verdict"] != "approve" for r in good
                ),
                "correct_candidate_errors": sum(r["status"] != "completed" for r in good),
                "conflict_trials": len(bad),
                "conflicts_revised": sum(
                    r["status"] == "completed" and r["review"]["verdict"] == "revise" for r in bad
                ),
                "missed_conflicts_approved": sum(
                    r["status"] == "completed" and r["review"]["verdict"] == "approve" for r in bad
                ),
                "uncertain_trials": len(unknown),
                "uncertain_clarified": sum(
                    r["status"] == "completed" and r["review"]["verdict"] == "clarify" for r in unknown
                ),
                "claim_matches": sum(r.get("claim_matches", 0) for r in valid),
                "claim_total": sum(len(r["expected_claims"]) for r in rows),
                "mean_seconds": round(statistics.mean(times), 3),
                "median_seconds": round(statistics.median(times), 3),
                "max_seconds": max(times),
                "input_tokens": sum((r.get("usage") or {}).get("input_tokens", 0) for r in rows),
                "output_tokens": sum((r.get("usage") or {}).get("output_tokens", 0) for r in rows),
            }
    return result


async def evaluate(settings, report_path, repeat=2):
    if repeat not in {1, 2, 3}:
        raise ValueError("repeat must be 1..3")
    root = project_root()
    data = root / "data/evaluation/reviewer-reliability.jsonl"
    cases = [json.loads(line) for line in data.read_text().splitlines() if line.strip()]
    baseline = json.loads((root / "data/evaluation/reviewer-baseline-contract.json").read_text())
    if baseline["output_schema"] != ReviewFindings.model_json_schema():
        raise ValueError("Baseline schema drift; frozen evaluator must not silently change")
    knowledge = KnowledgeService(settings)
    frozen = {c["id"]: build_case(knowledge, c) for c in cases}
    report = {
        "created_at": datetime.now(UTC).isoformat(),
        "status": "running",
        "model": settings.llm_model,
        "mode": settings.reviewer_reasoning_effort,
        "max_tokens": settings.reviewer_max_output_tokens,
        "repeat": repeat,
        "concurrency": 2,
        "dataset_sha256": hashlib.sha256(data.read_bytes()).hexdigest(),
        "index_version": knowledge.directory.name,
        "source_hashes": knowledge.manifest["source_hashes"],
        "scope": "developer_authored_fixed_diagnostic_not_blind_holdout_or_production_accuracy",
        "trials": [],
    }
    for case in cases:
        _, payload, _ = frozen[case["id"]]
        case["review_input_chars"] = len(json.dumps(payload, ensure_ascii=False))
        case["source_blocks"] = len(payload["full_read_evidence"])
        case["source_chars"] = sum(len(s["text"]) for e in payload["full_read_evidence"] for s in e["spans"])
    report["case_manifest"] = [
        {k: c[k] for k in ("id", "length_group", "source_blocks", "source_chars", "review_input_chars")}
        for c in cases
    ]
    report_path.parent.mkdir(parents=True, exist_ok=True)

    def save():
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2))

    save()
    # No labels/rationale/pair IDs are in payload or either system prompt.
    inputs = {}
    for c in cases:
        system, payload, _ = frozen[c["id"]]
        inputs[c["id"]] = {
            "payload": payload,
            "baseline_system": baseline["system_prompt"],
            "current_system": system,
        }
    report_path.with_name(report_path.stem + "-inputs.json").write_text(
        json.dumps(inputs, ensure_ascii=False, indent=2)
    )
    lock = asyncio.Semaphore(2)
    async with provider(settings) as model:

        async def trial(c, arm, n):
            system, payload, maps = frozen[c["id"]]
            schema = baseline["output_schema"] if arm == "baseline" else ReviewChecks.model_json_schema()
            messages = [
                SystemMessage(content=baseline["system_prompt"] if arm == "baseline" else system),
                HumanMessage(content=json.dumps(payload, ensure_ascii=False)),
            ]
            tool = {
                "type": "function",
                "function": {
                    "name": "submit_review",
                    "description": "Submit evidence-based review; never execute actions.",
                    "parameters": schema,
                },
            }
            signature = json.dumps(
                {
                    "messages": [m.content for m in messages],
                    "tool": tool,
                    "options": output_options(settings, reviewer=True),
                },
                ensure_ascii=False,
                sort_keys=True,
            )
            async with lock:
                row = {
                    "id": c["id"],
                    "length_group": c["length_group"],
                    "arm": arm,
                    "repeat": n,
                    "status": "running",
                    "expected_verdict": c["expected_verdict"],
                    "expected_claims": c["expected_claims"],
                    "input_sha256": hashlib.sha256(signature.encode()).hexdigest(),
                }
                report["trials"].append(row)
                save()
                t = time.monotonic()
                budget = CallBudget(1, 1, timeout=120)
                try:
                    reply = await budget.call(
                        model.bind_tools([tool], **output_options(settings, reviewer=True)), messages
                    )
                    row.update(
                        usage=reply.usage_metadata,
                        tool_calls=reply.tool_calls,
                        invalid_tool_calls=reply.invalid_tool_calls,
                        response_content=reply.content,
                        finish_reason=reply.response_metadata.get("finish_reason"),
                    )
                    if len(reply.tool_calls) != 1 or reply.tool_calls[0]["name"] != "submit_review":
                        raise ValueError("Missing valid review tool call")
                    raw = reply.tool_calls[0]["args"]
                    if arm == "baseline":
                        ReviewFindings.model_validate(raw)
                        row["schema_valid"] = True
                        resolved = resolve_findings(raw, *maps)
                        checks = {cid: "supported" for cid in maps[0]}
                        for finding in raw["issues"]:
                            cid = finding["claim_ref"]
                            state = {
                                "blocking": "conflict",
                                "context_needed": "uncertain",
                                "suggestion": "supported",
                            }[finding["category"]]
                            if checks[cid] != "conflict":
                                checks[cid] = state
                    else:
                        ReviewChecks.model_validate(raw)
                        row["schema_valid"] = True
                        resolved = resolve_checks(raw, *maps)
                        checks = {check["claim_ref"]: check["assessment"] for check in raw["checks"]}
                    decision = ReviewDecision.model_validate(resolved)
                    row.update(
                        status="completed",
                        review=decision.model_dump(),
                        claim_assessments=checks,
                        verdict_match=decision.verdict == c["expected_verdict"],
                        claim_matches=sum(
                            checks.get(cid) == expected for cid, expected in c["expected_claims"].items()
                        ),
                    )
                except Exception as exc:
                    row.update(
                        status="failed", error_type=type(exc).__name__, error_code=getattr(exc, "code", None)
                    )
                    if hasattr(exc, "errors") and callable(exc.errors):
                        row["validation_errors"] = [
                            {"location": list(e["loc"]), "message": e["msg"]} for e in exc.errors()
                        ]
                row["elapsed_seconds"] = round(time.monotonic() - t, 3)
                save()
                print(
                    json.dumps(
                        {
                            k: row.get(k)
                            for k in ("id", "arm", "repeat", "status", "elapsed_seconds", "verdict_match")
                        }
                    ),
                    flush=True,
                )

        tasks = []
        for n in range(1, repeat + 1):
            for c in cases:
                # Alternate which arm starts first; same two connections at most for both.
                for arm in ("baseline", "current") if n % 2 else ("current", "baseline"):
                    tasks.append(trial(c, arm, n))
        await asyncio.gather(*tasks)
    report["status"] = "finished"
    report["metrics"] = summarize(report["trials"])
    save()
    return report
