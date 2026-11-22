"""Explicit paid diagnostic: repeat one frozen Chat Completions JSON body verbatim.

Uses HTTPX directly to isolate network/response phases; no generation, tools, SDK
retries, or changes to the frozen inference parameters. Raw inputs/results stay local.
"""

import argparse
import asyncio
import hashlib
import json
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

from it_helpdesk.config import Settings
from it_helpdesk.reviewer import ReviewDecision


async def run(args):
    settings = Settings()
    if not settings.model_configured:
        raise ValueError("Model configuration required")
    frozen = json.loads(args.input.read_text())
    payload = frozen["payload"]
    if payload.get("stream") is not False:
        raise ValueError("This diagnostic expects the existing non-streaming review payload")
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    fingerprint = hashlib.sha256(body).hexdigest()
    if fingerprint != frozen["payload_sha256"]:
        raise ValueError("Frozen payload fingerprint mismatch")
    report = {
        "created_at": datetime.now(UTC).isoformat(),
        "model": payload["model"],
        "payload_sha256": fingerprint,
        "payload_bytes": len(body),
        "http_timeout_seconds": settings.llm_timeout_seconds,
        "per_trial_wall_timeout_seconds": args.wall_timeout,
        "repetitions": args.repeat,
        "transport": "httpx_direct_nonstreaming_no_sdk_retries",
        "limitations": "Fresh connection per trial; transport differs from full agent SDK path. "
        "Headers/body timings cannot distinguish provider queueing from inference.",
        "status": "running",
        "trials": [],
    }

    def save():
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2))

    save()
    for number in range(1, args.repeat + 1):
        start = time.monotonic()
        trial = {"number": number, "payload_sha256": fingerprint, "status": "running", "events": []}
        report["trials"].append(trial)

        def event(phase, **fields):
            trial["events"].append({"phase": phase, "seconds": round(time.monotonic() - start, 3), **fields})
            save()

        async def trace(name, info):
            # Record event names only: trace data may include headers/URLs/credentials.
            event(name)

        try:
            async with asyncio.timeout(args.wall_timeout):
                async with httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as client:
                    request = client.build_request(
                        "POST",
                        settings.llm_base_url.rstrip("/") + "/chat/completions",
                        content=body,
                        headers={
                            "Authorization": "Bearer " + settings.llm_api_key.get_secret_value(),
                            "Content-Type": "application/json",
                        },
                        extensions={"trace": trace},
                    )
                    event("request_ready")
                    response = await client.send(request, stream=True)
                    event("response_headers", http_status=response.status_code)
                    try:
                        chunks = []
                        async for chunk in response.aiter_bytes():
                            if not chunks:
                                event("first_body_bytes")
                            chunks.append(chunk)
                        raw = b"".join(chunks)
                        event("response_body_complete", bytes=len(raw))
                    finally:
                        await response.aclose()
                    if response.status_code != 200:
                        trial.update(status="http_error", http_status=response.status_code)
                    else:
                        value = json.loads(raw)
                        event("json_parsed")
                        message = value["choices"][0]["message"]
                        calls = message.get("tool_calls", [])
                        if len(calls) != 1 or calls[0]["function"]["name"] != "submit_review":
                            raise ValueError("Unexpected review response")
                        decision = ReviewDecision.model_validate(
                            json.loads(calls[0]["function"]["arguments"])
                        )
                        event("review_schema_validated")
                        trial.update(
                            status="completed",
                            review=decision.model_dump(),
                            usage=value.get("usage"),
                            returned_model=value.get("model"),
                        )
        except Exception as exc:
            trial.update(status="failed", error_type=type(exc).__name__)
            event("request_failed", error_type=type(exc).__name__)
        finally:
            trial["elapsed_seconds"] = round(time.monotonic() - start, 3)
            save()
        print(
            json.dumps({k: v for k, v in trial.items() if k not in ("events", "review", "usage")}), flush=True
        )
    report["status"] = "finished"
    save()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Repeat a frozen review; makes paid model requests")
    parser.add_argument("--input", type=Path, default=Path("var/frozen-review-input.json"))
    parser.add_argument("--report", type=Path, default=Path("var/review-replay.json"))
    parser.add_argument("--repeat", type=int, choices=range(1, 6), default=3)
    parser.add_argument("--wall-timeout", type=int, choices=range(1, 181), default=180)
    asyncio.run(run(parser.parse_args()))
