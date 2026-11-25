import asyncio
import json
import platform
import shutil
import sys
from pathlib import Path

import typer
from pydantic import ValidationError

from it_helpdesk.accounts import validate_user
from it_helpdesk.config import Settings
from it_helpdesk.contracts import DomainError, TicketPayload
from it_helpdesk.embedding import MODEL_REVISION, prepare_model
from it_helpdesk.helpdesk import AskRequest, Helpdesk
from it_helpdesk.llm import DEFAULT_MAX_CALLS, smoke
from it_helpdesk.mcp_client import MCPTools
from it_helpdesk.retrieval import KnowledgeService, build_index
from it_helpdesk.retrieval_eval import evaluate
from it_helpdesk.services import BusinessService
from it_helpdesk.storage import TaskStore, initialize_databases
from it_helpdesk.task_memory import AttemptOutcome
from it_helpdesk.workflow import Application

app = typer.Typer(help="合成企业 IT 服务台：CLI、MCP 与可恢复工单。")


def output(value):
    typer.echo(json.dumps(value, ensure_ascii=False, indent=2))


def run(coro, *, task_id=None):
    context = {"task_id": task_id} if task_id else {}
    try:
        return asyncio.run(coro)
    except DomainError as exc:
        output({"ok": False, "error_code": exc.code, "retryable": exc.retryable, **context})
        raise typer.Exit(1) from exc
    except Exception as exc:
        # Never print provider exception bodies, keys, paths or SQL.
        output(
            {
                "ok": False,
                "error_type": type(exc).__name__,
                "status": "failed_or_unknown",
                "hint": (
                    "问答未完成，请使用同一 task_id 重试。"
                    if task_id
                    else "若写动作已派发，请保留 task_id 并 resume；不要另建动作。"
                ),
                **context,
            }
        )
        raise typer.Exit(1) from exc


@app.command()
def doctor():
    settings = Settings()
    output(
        {
            "python": platform.python_version(),
            "kernel": platform.release(),
            "uv_on_path": bool(shutil.which("uv")),
            "project_environment": Path(sys.prefix).resolve()
            == (Path(__file__).resolve().parents[2] / ".venv").resolve(),
            "demo_mode": settings.app_demo_mode,
            "embedding_backend": settings.embedding_backend,
            "model_configured": settings.model_configured,
            "config_present": {
                "base_url": bool(settings.llm_base_url),
                "api_key": bool(settings.llm_api_key.get_secret_value()),
                "model": bool(settings.llm_model),
            },
            "index_built": (settings.app_data_dir / "current-index.json").exists(),
        }
    )


@app.command("llm-smoke")
def llm_smoke(streaming: bool = False, max_calls: int = typer.Option(6, min=1, max=10)):
    settings = Settings()
    report = run(smoke(settings, streaming=streaming, max_calls=max_calls))
    settings.initialize()
    (settings.app_data_dir / "llm-capabilities.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2)
    )
    output(report)
    if report["status"] != "passed":
        raise typer.Exit(2)


@app.command("seed-demo", hidden=True)
@app.command("init-db", help="初始化演示数据库表结构，不插入业务记录。")
def init_db():
    settings = Settings()
    settings.initialize()
    initialize_databases(settings.app_data_dir)
    output(
        {
            "ok": True,
            "is_mock": True,
            "databases": ["business.sqlite", "application.sqlite"],
            "tables": [
                "tickets",
                "ledger",
                "ticket_events",
                "tasks",
                "actions",
                "task_turns",
                "ticket_drafts",
            ],
            "records_inserted": 0,
        }
    )


@app.command("build-index")
def build_index_command():
    output(build_index(Settings()))


@app.command("embedding-prepare")
def embedding_prepare(revision: str = MODEL_REVISION):
    """显式下载中文 BGE small CPU 模型，输出固定快照路径。"""
    settings = Settings()
    try:
        output(prepare_model(settings.app_data_dir / "models", revision))
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        output({"status": "pending", "error_type": type(exc).__name__, "hint": "见 docs/embedding.md"})
        raise typer.Exit(2) from exc


@app.command("retrieval-eval")
def retrieval_eval(
    cases: Path = Path("data/evaluation/retrieval.jsonl"),
    report: Path = Path("var/retrieval-evaluation.json"),
    allow_fake: bool = False,
    without_product: bool = False,
):
    """评测独立手写问题的向量排序；不调用生成模型。"""
    result = evaluate(Settings(), cases, allow_fake=allow_fake, without_product=without_product)
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    output(result)
    if result["status"] not in {"passed", "contract_only"}:
        raise typer.Exit(2)


@app.command("reviewer-eval")
def reviewer_eval(
    report: Path = Path("var/reviewer-evaluation.json"),
    cases: Path | None = None,
    repeat: int = typer.Option(1, min=1, max=3),
):
    """显式调用真实模型审查固定候选，会产生API费用；不是生成答案盲测。"""
    from it_helpdesk.reviewer_eval import evaluate_reviewer

    result = run(evaluate_reviewer(Settings(), cases, repeat=repeat))
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    output(result)
    if result["status"] != "passed":
        raise typer.Exit(2)


@app.command("reviewer-reliability")
def reviewer_reliability(
    report: Path = Path("var/reviewer-reliability.json"), repeat: int = typer.Option(2, min=1, max=3)
):
    """付费：短中长12题、修改前后对照，每轮24次请求；默认重复2轮。"""
    from it_helpdesk.reviewer_reliability import evaluate

    result = run(evaluate(Settings(), report, repeat))
    output({"status": result["status"], "metrics": result["metrics"], "report": str(report)})


@app.command("inspect-chunks")
def inspect_chunks(parent_id: str | None = None, limit: int = typer.Option(10, min=1, max=100)):
    """查看当前索引的知识块及章节来源，可按父文档筛选。"""
    knowledge = KnowledgeService(Settings())
    records = list(knowledge.vector.index.records)
    matches = [r for r in records if parent_id is None or r["metadata"]["parent_id"] == parent_id]
    output(
        {
            "index_version": knowledge.directory.name,
            "total_chunks": len(records),
            "matched_chunks": len(matches),
            "chunks": matches[:limit],
        }
    )


@app.command("retrieve-debug")
def retrieve_debug(
    query: str,
    os_name: str | None = None,
    client_version: str | None = None,
    limit: int = typer.Option(5, min=1, max=10),
):
    output(
        KnowledgeService(Settings()).search(query, {"os": os_name, "client_version": client_version}, limit)
    )


@app.command("flow-read")
def flow_read(
    flow_id: str,
    index_version: str,
    os_name: str | None = None,
    client_version: str | None = None,
    product: str | None = None,
):
    """按搜索返回的快照读取完整业务单元，不重新做向量查询。"""
    try:
        output(
            KnowledgeService(Settings()).get_business_flow(
                flow_id, index_version, {"os": os_name, "client_version": client_version, "product": product}
            )
        )
    except DomainError as exc:
        output({"ok": False, "error_code": exc.code})
        raise typer.Exit(1) from exc


@app.command("mcp-smoke")
def mcp_smoke(user: str = "alice"):
    async def probe():
        async with MCPTools(Settings(), user) as tools:
            devices, status = await asyncio.gather(
                tools.call("get_my_devices", {}), tools.call("get_service_status", {"service_name": "vpn"})
            )
            evidence = await tools.call("search_knowledge", {"query": "VPN E102", "limit": 3})
            if not all(r["ok"] for r in (devices, status, evidence)):
                raise DomainError("MCP_SMOKE_FAILED")
            return {
                "ok": True,
                "tools": list(tools.schemas),
                "devices": devices,
                "status": status,
                "evidence_count": len(evidence["data"]["evidence"]),
            }

    output(run(probe()))


@app.command("ask")
def ask_command(
    question: str,
    backend: str = "fake",
    user: str = "alice",
    max_calls: int = typer.Option(DEFAULT_MAX_CALLS, min=1, max=20),
    task_id: str | None = typer.Option(None, help="继续已有排障任务。省略则创建新任务。"),
    attempted_step: str | None = typer.Option(None, help="登记用户实际做过的一个步骤。"),
    outcome: AttemptOutcome | None = typer.Option(None, help="已登记步骤的结果。"),
    reset_context: bool = typer.Option(False, help="为同一任务开始新的设备上下文。"),
):
    if backend not in {"fake", "live"}:
        raise typer.BadParameter("backend 必须为 fake 或 live。")
    try:
        request = AskRequest(
            question=question, attempted_step=attempted_step, outcome=outcome, reset_context=reset_context
        )
    except ValidationError as exc:
        raise typer.BadParameter("问题须为 1–4000 字，操作须为 1–500 字，登记结果时须填写操作。") from exc

    try:
        service = Helpdesk(Settings(), user)
        task_id = task_id or service.new_task()["task_id"]
    except DomainError as exc:
        output({"ok": False, "error_code": exc.code, "retryable": exc.retryable})
        raise typer.Exit(1) from exc
    output(run(service.ask(task_id, request, backend=backend, max_calls=max_calls), task_id=task_id))


@app.command("task-show")
def task_show(task_id: str, user: str = "alice"):
    """查看当前设备范围的事实、近期对话和用户报告过的操作。"""

    async def inspect():
        return Helpdesk(Settings(), user).task(task_id)

    output(run(inspect()))


@app.command("ticket-confirm")
def ticket_confirm(
    task_id: str,
    draft_id: str,
    user: str = "alice",
    fault: str | None = typer.Option(None, hidden=True),
):
    """确认指定版本的草稿并提交工单。可用同一编号重试。"""

    async def confirm():
        return await Helpdesk(Settings(), user).write(task_id, draft_id=draft_id, fault=fault)

    result = run(confirm())
    output(result)
    if not result["result"]["ok"]:
        raise typer.Exit(1)


@app.command("ticket-create")
def ticket_create(
    title: str,
    description: str,
    authorize: bool = False,
    user: str = "alice",
    task_id: str | None = None,
    prepare_only: bool = False,
    fault: str | None = typer.Option(None, hidden=True),
):
    try:
        application = Application(Settings(), user)
        task = application.prepare_ticket(
            TicketPayload(title=title, description=description), authorize, task_id
        )
    except DomainError as exc:
        output({"ok": False, "error_code": exc.code})
        raise typer.Exit(1) from exc
    # Printed before any dispatch, so even process death leaves a reviewable recovery handle.
    output({"prepared": True, **task})
    if not prepare_only:
        output(run(application.run(task["task_id"], fault=fault)))


@app.command()
def resume(task_id: str, user: str = "alice", replay: bool = False):
    async def recover():
        return await Application(Settings(), user).run(task_id, replay=replay)

    output(run(recover()))


@app.command()
def tasks(user: str = "alice"):
    async def list_owned():
        settings = Settings()
        settings.initialize()
        initialize_databases(settings.app_data_dir)
        return TaskStore(settings.app_data_dir).list_tasks(validate_user(user, settings.app_data_dir))

    output(run(list_owned()))


@app.command()
def tickets(user: str = "alice"):
    async def list_owned():
        settings = Settings()
        settings.initialize()
        initialize_databases(settings.app_data_dir)
        return BusinessService(settings.app_data_dir, user).list_tickets()

    output(run(list_owned()))


@app.command()
def web(port: int = typer.Option(8765, min=1, max=65535), demo_faults: bool = False):
    """运行仅绑定本机的服务台演示页面。"""
    import uvicorn

    from it_helpdesk.web import create_app

    uvicorn.run(create_app(Settings(), allow_faults=demo_faults), host="127.0.0.1", port=port)


if __name__ == "__main__":
    app()
