import asyncio
import json
import platform
import shutil
import sys
from pathlib import Path

import typer

from it_helpdesk.config import Settings
from it_helpdesk.contracts import DomainError, TicketPayload
from it_helpdesk.embedding import MODEL_REVISION, prepare_model
from it_helpdesk.llm import ask, smoke
from it_helpdesk.mcp_client import MCPTools
from it_helpdesk.retrieval import KnowledgeService, build_index
from it_helpdesk.retrieval_eval import evaluate
from it_helpdesk.services import BusinessService, validate_user
from it_helpdesk.storage import TaskStore, initialize_databases
from it_helpdesk.workflow import Application

app = typer.Typer(help="合成企业 IT 服务台：CLI、MCP 与可恢复工单。")


def output(value):
    typer.echo(json.dumps(value, ensure_ascii=False, indent=2))


def run(coro):
    try:
        return asyncio.run(coro)
    except DomainError as exc:
        output({"ok": False, "error_code": exc.code, "retryable": exc.retryable})
        raise typer.Exit(1) from exc
    except Exception as exc:
        # Never print provider exception bodies, keys, paths or SQL.
        output(
            {
                "ok": False,
                "error_type": type(exc).__name__,
                "status": "failed_or_unknown",
                "hint": "若写动作已派发，请保留 task_id 并 resume；不要另建动作。",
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
            "tables": ["tickets", "ledger", "ticket_events", "tasks", "actions"],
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
    question: str, backend: str = "fake", user: str = "alice", max_calls: int = typer.Option(8, min=1, max=20)
):
    async def perform():
        settings = Settings()
        async with MCPTools(settings, user) as tools:
            return await ask(settings, tools, question, backend=backend, max_calls=max_calls)

    output(run(perform()))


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
    validate_user(user)
    application = Application(Settings(), user)
    try:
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
    output(run(Application(Settings(), validate_user(user)).run(task_id, replay=replay)))


@app.command()
def tasks(user: str = "alice"):
    settings = Settings()
    settings.initialize()
    initialize_databases(settings.app_data_dir)
    output(TaskStore(settings.app_data_dir).list_tasks(validate_user(user)))


@app.command()
def tickets(user: str = "alice"):
    settings = Settings()
    settings.initialize()
    initialize_databases(settings.app_data_dir)
    output(BusinessService(settings.app_data_dir, user).list_tickets())


if __name__ == "__main__":
    app()
