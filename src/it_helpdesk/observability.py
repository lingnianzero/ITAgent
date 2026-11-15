import asyncio
import fcntl
import json
from datetime import UTC, datetime
from pathlib import Path


class Trace:
    """Allowlisted structured events; no raw prompts, payloads, keys or provider error bodies."""

    def __init__(self, directory: Path, trace_id: str):
        self.path = directory / "traces.jsonl"
        self.trace_id = trace_id

    async def emit(self, event: str, **fields):
        allowed = {"task_id", "operation_id", "thread_id", "state", "error_type", "ok"}
        record = {
            "timestamp": datetime.now(UTC).isoformat(),
            "trace_id": self.trace_id,
            "event": event,
            **{k: v for k, v in fields.items() if k in allowed},
        }

        def append():
            with self.path.open("a", encoding="utf-8") as stream:
                fcntl.flock(stream, fcntl.LOCK_EX)
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                stream.flush()

        await asyncio.to_thread(append)
