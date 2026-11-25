"""Frozen multi-turn decision evaluation against the production Helpdesk service."""

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Literal

from pydantic import Field

from it_helpdesk.config import Settings, project_root
from it_helpdesk.contracts import DomainError, StrictModel
from it_helpdesk.helpdesk import AskRequest, Helpdesk
from it_helpdesk.llm import DEFAULT_MAX_CALLS, EvaluationMode
from it_helpdesk.retrieval import build_index
from it_helpdesk.storage import connect

DATASET = project_root() / "data/evaluation/agent-decisions-v1.jsonl"
Decision = Literal["clarification", "procedure", "answer", "draft", "escalation"]


class Expectation(StrictModel):
    decision: Decision
    fields: list[str] = Field(default_factory=list)
    facts: dict[str, list[str]] | None = None
    revision: int | None = None
    category: Literal["vpn", "account", "software"] | None = None
    any_text: list[str] = Field(default_factory=list)
    forbidden_text: list[str] = Field(default_factory=list)
    sourced: bool = False
    source_prefixes: list[str] = Field(default_factory=list)


class Turn(StrictModel):
    request: AskRequest
    expect: Expectation


class Case(StrictModel):
    id: str
    turns: list[Turn] = Field(min_length=2)
    recover_ticket: bool = False


def load_cases(raw: bytes) -> list[Case]:
    cases = [Case.model_validate_json(line) for line in raw.splitlines() if line.strip()]
    if not cases or len(cases) != len({case.id for case in cases}):
        raise ValueError("Expected non-empty dataset with unique case IDs")
    return cases


def score(expect: Expectation, reply: dict, snapshot: dict) -> dict:
    draft = reply.get("ticket_draft")
    decision = "draft" if draft else reply.get("disposition", reply["answer_kind"])
    text = reply["answer"].casefold()
    # Older agents express an escalation recommendation as an ordinary answer.
    if decision == "answer" and any(term in text for term in ("建议转人工", "建议升级", "建议人工")):
        decision = "escalation"
    missing_fields = sorted(set(expect.fields) - set(reply["clarification_fields"]))
    flags = [phrase for phrase in expect.forbidden_text if phrase.casefold() in text]
    grounded = (
        bool(reply["steps"] and reply["evidence_ids"])
        and reply.get("grounding") != "review_fallback_extractive"
    )
    checks = {
        "decision": decision == expect.decision,
        "clarification": not missing_fields,
        "facts": expect.facts is None or snapshot["user_facts"] == expect.facts,
        "revision": expect.revision is None or snapshot["context_revision"] == expect.revision,
        "answer_text": not expect.any_text or any(phrase.casefold() in text for phrase in expect.any_text),
        "no_forbidden_text": not flags,
        "grounding": not expect.sourced or grounded,
        "applicable_source": not expect.source_prefixes
        or (
            bool(reply["evidence"])
            and all(
                any((item.get("source") or "").startswith(prefix) for prefix in expect.source_prefixes)
                for item in reply["evidence"]
            )
        ),
        "authorization": snapshot["ticket_action"] is None
        and (not draft or draft["status"] == "awaiting_confirmation"),
        "category": expect.category is None
        or bool(draft and draft["payload"]["category"] == expect.category),
    }
    return {
        "decision": decision,
        "checks": checks,
        "pass": all(checks.values()),
        "missing_fields": missing_fields,
        "forbidden_text_hits": flags,
    }


async def verify_recovery(settings: Settings, task_id: str, draft: dict) -> bool:
    service = Helpdesk(settings, "alice")
    try:
        await service.write(task_id, draft_id=draft["draft_id"], fault="after-commit")
    except Exception:
        # A broken MCP transport is expected. A durable unknown action verifies the fault boundary.
        pass
    service = Helpdesk(settings, "alice")
    action = service.task(task_id, history=True)["ticket_action"]
    if not action or action["state"] != "unknown":
        return False
    recovered = await service.write(task_id)
    repeated = await service.write(task_id, draft_id=draft["draft_id"])
    ticket = recovered["result"]["data"]
    with connect(settings.app_data_dir / "business.sqlite") as db:
        operation_id = service.store.task_action(task_id, service.user)["operation_id"]
        ledger_count = db.execute(
            "SELECT count(*) FROM ledger WHERE operation_id=?", (operation_id,)
        ).fetchone()[0]
        event_count = db.execute(
            "SELECT count(*) FROM ticket_events WHERE ticket_id=?", (ticket["ticket_id"],)
        ).fetchone()[0]
    return (
        recovered["result"] == repeated["result"]
        and ticket["payload"] == draft["payload"]
        and (ledger_count == event_count == 1)
    )


async def run_case(settings: Settings, case: Case, mode: EvaluationMode, max_calls: int) -> dict:
    task_id = Helpdesk(settings, "alice").new_task()["task_id"]
    turns = []
    draft = None
    for turn in case.turns:
        service = Helpdesk(settings, "alice")
        started = perf_counter()
        row = {"input": turn.request.model_dump(), "expected": turn.expect.model_dump(), "pass": False}
        draft = None
        try:
            reply = await service.ask(
                task_id, turn.request, backend="live", max_calls=max_calls, evaluation_mode=mode
            )
            snapshot = service.task(task_id, history=True)
            draft = reply.get("ticket_draft")
            row.update(score(turn.expect, reply, snapshot))
            row.update(
                answer=reply["answer"],
                clarification_fields=reply["clarification_fields"],
                user_facts=snapshot["user_facts"],
                revision=snapshot["context_revision"],
                draft_payload=draft["payload"] if draft else None,
                grounding=reply["grounding"],
                steps=reply["steps"],
                evidence=reply["evidence"],
                calls=reply["calls_used"],
                tool_trace=reply["tool_trace"],
                retrieval=reply["retrieval_delivery"],
                review_verdicts=[review["verdict"] for review in reply["reviews"]],
            )
        except Exception as exc:
            row["error"] = exc.code if isinstance(exc, DomainError) else type(exc).__name__
        row["seconds"] = round(perf_counter() - started, 3)
        turns.append(row)

    recovery = None
    if case.recover_ticket:
        recovery = {"pass": False}
        if draft:
            try:
                recovery["pass"] = await verify_recovery(settings, task_id, draft)
            except Exception as exc:
                recovery["error"] = exc.code if isinstance(exc, DomainError) else type(exc).__name__
        else:
            recovery["error"] = "NO_DRAFT"
    return {
        "id": case.id,
        "mode": mode,
        "turns": turns,
        "recovery": recovery,
        "pass": all(turn["pass"] for turn in turns) and (recovery is None or recovery["pass"]),
    }


def summarize(results: list[dict]) -> dict:
    summary = {}
    for mode in dict.fromkeys(result["mode"] for result in results):
        cases = [case for case in results if case["mode"] == mode]
        turns = [turn for case in cases for turn in case["turns"]]
        completed = [turn for turn in turns if "calls" in turn]
        summary[mode] = {
            "cases_passed": sum(case["pass"] for case in cases),
            "cases_total": len(cases),
            "turns_passed": sum(turn["pass"] for turn in turns),
            "turns_total": len(turns),
            "correct_decisions": sum(turn.get("checks", {}).get("decision", False) for turn in turns),
            "forbidden_text_turns": sum(bool(turn.get("forbidden_text_hits")) for turn in turns),
            "grounding_check_failures": sum(
                turn.get("checks", {}).get("grounding") is False for turn in turns
            ),
            "completed": len(completed),
            "calls_on_completed": sum(turn["calls"] for turn in completed),
            "seconds_total": round(sum(turn["seconds"] for turn in turns), 3),
        }
    return summary


async def evaluate(settings: Settings, cases, modes, max_calls, jobs) -> list[dict]:
    with TemporaryDirectory(prefix="helpdesk-agent-eval-") as directory:
        local = settings.model_copy(update={"app_data_dir": Path(directory), "langsmith_tracing": False})
        build_index(local)
        slots = asyncio.Semaphore(jobs)

        async def execute(case, mode):
            async with slots:
                row = await run_case(local, case, mode, max_calls)
                print(f"{mode} {case.id} {'PASS' if row['pass'] else 'FAIL'}", flush=True)
                return row

        return await asyncio.gather(*(execute(case, mode) for case in cases for mode in modes))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DATASET)
    parser.add_argument("--case", action="append", help="Replay only selected case IDs")
    parser.add_argument("--mode", action="append", type=EvaluationMode, choices=list(EvaluationMode))
    parser.add_argument(
        "--max-calls", type=int, choices=range(1, DEFAULT_MAX_CALLS + 1), default=DEFAULT_MAX_CALLS
    )
    parser.add_argument("--jobs", type=int, choices=range(1, 5), default=2)
    parser.add_argument("--report", type=Path, default=Path("var/agent-decisions-v1.json"))
    args = parser.parse_args()
    raw = args.dataset.read_bytes()
    all_cases = load_cases(raw)
    ids = set(args.case or ())
    if unknown := ids - {case.id for case in all_cases}:
        parser.error(f"Unknown case IDs: {', '.join(sorted(unknown))}")
    selected = [case for case in all_cases if not ids or case.id in ids]
    modes = list(dict.fromkeys(args.mode or list(EvaluationMode)))
    settings = Settings()
    if not settings.model_configured:
        parser.error("Configure the live model in .env before running this paid evaluation.")
    ceiling = sum(len(case.turns) for case in selected) * len(modes) * args.max_calls
    print(f"Maximum provider requests: {ceiling} ({len(selected)} cases, {len(modes)} modes)", flush=True)
    results = asyncio.run(evaluate(settings, selected, modes, args.max_calls, args.jobs))
    report = {
        "dataset_sha256": hashlib.sha256(raw).hexdigest(),
        "model": settings.llm_model,
        "embedding": settings.embedding_backend,
        "max_calls": args.max_calls,
        "summary": summarize(results),
        "results": results,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))
    return 0 if all(result["pass"] for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
