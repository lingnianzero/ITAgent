"""Explicit paid frozen-input benchmark; 18 calls by default, two concurrent at most."""

import argparse
import asyncio
import copy
import hashlib
import json
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

from it_helpdesk.config import Settings
from it_helpdesk.model_options import is_deepseek, output_options
from it_helpdesk.reviewer import ReviewDecision


async def run(args):
    settings = Settings()
    if not settings.model_configured or not is_deepseek(settings):
        raise ValueError("Configured official DeepSeek API required")
    report = {
        "created_at": datetime.now(UTC).isoformat(),
        "model": settings.llm_model,
        "max_tokens": args.max_tokens,
        "wall_timeout_seconds": args.timeout,
        "concurrency": 2,
        "repeat": args.repeat,
        "trials": [],
        "status": "running",
        "scoring": "full: revise with blocking applicability/missing_condition for mock health branch; "
        "short: approve (suggestions permitted). Human-authored coarse labels, not broad accuracy.",
    }
    semaphore = asyncio.Semaphore(2)

    def save():
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2))

    async def trial(kind, mode, repetition):
        frozen = json.loads((args.inputs / f"frozen-review-scope-{kind}.json").read_text())
        payload = copy.deepcopy(frozen["payload"])
        payload.pop("max_completion_tokens", None)
        payload["model"] = settings.llm_model
        configured = settings.model_copy(
            update={
                "reviewer_max_output_tokens": args.max_tokens,
                "reviewer_reasoning_effort": mode,
            }
        )
        payload.update(output_options(configured, reviewer=True)["extra_body"])
        serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        async with semaphore:
            row = {
                "input": kind,
                "mode": mode,
                "repeat": repetition,
                "status": "running",
                "payload_sha256": hashlib.sha256(serialized).hexdigest(),
            }
            report["trials"].append(row)
            start = time.monotonic()
            save()
            try:
                async with asyncio.timeout(args.timeout):
                    async with httpx.AsyncClient(timeout=args.timeout) as client:
                        request = client.build_request(
                            "POST",
                            settings.llm_base_url.rstrip("/") + "/chat/completions",
                            content=serialized,
                            headers={
                                "Content-Type": "application/json",
                                "Authorization": "Bearer " + settings.llm_api_key.get_secret_value(),
                            },
                        )
                        response = await client.send(request, stream=True)
                        row.update(
                            headers_seconds=round(time.monotonic() - start, 3),
                            http_status=response.status_code,
                        )
                        save()
                        chunks = []
                        try:
                            async for chunk in response.aiter_bytes():
                                if not chunks:
                                    row["first_body_seconds"] = round(time.monotonic() - start, 3)
                                chunks.append(chunk)
                        finally:
                            await response.aclose()
                        row["body_complete_seconds"] = round(time.monotonic() - start, 3)
                        value = json.loads(b"".join(chunks))
                        if response.status_code != 200:
                            row.update(status="http_error", error_code=value.get("error", {}).get("code"))
                        else:
                            choice = value["choices"][0]
                            row.update(
                                usage=value.get("usage"),
                                finish_reason=choice.get("finish_reason"),
                                returned_model=value.get("model"),
                            )
                            calls = choice["message"].get("tool_calls", [])
                            args_value = json.loads(calls[0]["function"]["arguments"]) if calls else None
                            row["raw_review"] = args_value
                            if len(calls) != 1 or calls[0]["function"]["name"] != "submit_review":
                                raise ValueError("Missing review tool output")
                            decision = ReviewDecision.model_validate(args_value)
                            row.update(status="completed", review=decision.model_dump())
                            scope_data = json.loads(payload["messages"][1]["content"])
                            known = {e["evidence_id"] for e in scope_data["full_read_evidence"]}
                            row["citations_valid"] = all(
                                set(i.evidence_ids) <= known for i in decision.issues
                            )
                            row["label_match"] = row["citations_valid"] and (
                                decision.verdict == "approve"
                                if kind == "short"
                                else decision.verdict == "revise"
                                and any(
                                    i.category == "blocking"
                                    and i.kind in {"applicability", "missing_condition"}
                                    for i in decision.issues
                                )
                            )
            except Exception as exc:
                row.update(status="failed", error_type=type(exc).__name__, label_match=False)
                if hasattr(exc, "errors"):
                    row["validation_errors"] = [
                        {"location": list(e["loc"]), "message": e["msg"]} for e in exc.errors()
                    ]
            finally:
                row["elapsed_seconds"] = round(time.monotonic() - start, 3)
                save()
                print(
                    json.dumps(
                        {
                            k: row.get(k)
                            for k in ("input", "mode", "repeat", "status", "elapsed_seconds", "label_match")
                        }
                    ),
                    flush=True,
                )

    # Interleave modes and input sizes to reduce systematic time-of-day effects.
    tasks = [
        trial(kind, mode, n)
        for n in range(1, args.repeat + 1)
        for mode in ("none", "low", "high")
        for kind in ("full", "short")
    ]
    await asyncio.gather(*tasks)
    report["status"] = "finished"
    save()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Paid reviewer benchmark; same model, 3 reasoning modes")
    parser.add_argument("--inputs", type=Path, default=Path("var"))
    parser.add_argument("--report", type=Path, default=Path("var/reviewer-modes-benchmark.json"))
    parser.add_argument("--repeat", type=int, choices=range(1, 4), default=3)
    parser.add_argument("--max-tokens", type=int, choices=range(4096, 65537), default=32768)
    parser.add_argument("--timeout", type=int, choices=range(60, 901), default=600)
    asyncio.run(run(parser.parse_args()))
