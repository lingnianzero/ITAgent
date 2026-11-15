import asyncio
import fcntl
import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import TypedDict

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph

from it_helpdesk.config import Settings
from it_helpdesk.contracts import DomainError, TicketPayload
from it_helpdesk.mcp_client import MCPTools
from it_helpdesk.observability import Trace
from it_helpdesk.services import validate_user
from it_helpdesk.storage import TaskStore, initialize_databases, new_id


class WriteState(TypedDict, total=False):
    task_id: str
    operation_id: str
    result: dict


@contextmanager
def task_lock(directory: Path, task_id: str):
    """Cross-process local task ownership, released by the OS even after a process kill."""
    locks = directory / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    with (locks / f"{task_id}.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise DomainError("TASK_BUSY", retryable=True) from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


class Application:
    def __init__(self, settings: Settings, user: str):
        self.settings, self.user = settings, validate_user(user)
        settings.initialize()
        initialize_databases(settings.app_data_dir)
        self.store = TaskStore(settings.app_data_dir)

    def prepare_ticket(self, payload: TicketPayload, authorized: bool, task_id: str | None = None) -> dict:
        if not authorized:
            raise DomainError("AUTHORIZATION_REQUIRED")
        task = self.store.get_task(task_id, self.user) if task_id else self.store.new_task(self.user)
        action = self.store.prepare(task["task_id"], self.user, payload, authorized=authorized)
        return {**task, "operation_id": action["operation_id"]}

    async def run(self, task_id: str, *, fault: str | None = None, replay: bool = False) -> dict:
        task = await asyncio.to_thread(self.store.get_task, task_id, self.user)
        action = await asyncio.to_thread(self.store.task_action, task_id, self.user)
        trace = Trace(self.settings.app_data_dir, new_id("trace"))
        await trace.emit(
            "run_started", task_id=task_id, operation_id=action["operation_id"], thread_id=task["thread_id"]
        )
        with task_lock(self.settings.app_data_dir, task_id):
            if fault == "after-prepare":
                os._exit(86)
            async with MCPTools(self.settings, self.user, knowledge=False, fault=fault) as tools:

                async def execute(state: WriteState):
                    current = await asyncio.to_thread(self.store.action, state["operation_id"], self.user)
                    if current["state"] in {"succeeded", "failed"}:
                        return {"result": json.loads(current["result"])}
                    await asyncio.to_thread(
                        self.store.update_action, current["operation_id"], self.user, "dispatched"
                    )
                    try:
                        result = await tools.call("create_ticket", {"operation_id": current["operation_id"]})
                        if fault == "after-result":
                            os._exit(86)
                    except BaseException as exc:
                        await asyncio.shield(
                            asyncio.to_thread(
                                self.store.update_action, current["operation_id"], self.user, "unknown"
                            )
                        )
                        await trace.emit(
                            "write_unknown",
                            task_id=task_id,
                            operation_id=current["operation_id"],
                            state="unknown",
                            error_type=type(exc).__name__,
                        )
                        raise
                    await trace.emit(
                        "write_result", task_id=task_id, operation_id=current["operation_id"], ok=result["ok"]
                    )
                    await asyncio.to_thread(
                        self.store.update_action,
                        current["operation_id"],
                        self.user,
                        "succeeded" if result["ok"] else "failed",
                        result,
                    )
                    return {"result": result}

                builder = StateGraph(WriteState)
                builder.add_node("execute_authorized_write", execute)
                builder.add_edge(START, "execute_authorized_write")
                builder.add_edge("execute_authorized_write", END)
                async with AsyncSqliteSaver.from_conn_string(
                    str(self.settings.app_data_dir / "checkpoints.sqlite")
                ) as saver:
                    graph = builder.compile(checkpointer=saver)
                    config = {"configurable": {"thread_id": task["thread_id"]}}
                    snapshot = await graph.aget_state(config)
                    if (
                        snapshot.values
                        and not replay
                        and (snapshot.next or action["state"] in {"succeeded", "failed"})
                    ):
                        result = (
                            await graph.ainvoke(None, config, durability="sync")
                            if snapshot.next
                            else snapshot.values
                        )
                    else:
                        result = await graph.ainvoke(
                            {"task_id": task_id, "operation_id": action["operation_id"]},
                            config,
                            durability="sync",
                        )
                    await trace.emit("run_completed", task_id=task_id, operation_id=action["operation_id"])
                    return {"task_id": task_id, "trace_id": trace.trace_id, **result}
