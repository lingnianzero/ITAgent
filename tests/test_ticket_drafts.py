import json
from contextlib import asynccontextmanager

import pytest
from langchain_core.messages import AIMessage
from typer.testing import CliRunner

from it_helpdesk import llm
from it_helpdesk.cli import app
from it_helpdesk.contracts import DomainError, TicketPayload
from it_helpdesk.retrieval import build_index
from it_helpdesk.storage import TaskStore, connect
from it_helpdesk.task_memory import TaskMemory


def test_replaced_and_stale_drafts_cannot_be_confirmed(settings):
    directory = settings.app_data_dir
    store = TaskStore(directory)
    task = store.new_task("alice")["task_id"]
    memory = TaskMemory(directory, task, "alice")
    reply = {"backend": "live", "answer": "答复", "evidence_ids": []}
    payload = TicketPayload(title="VPN 连不上", description="E102")

    def turn(question, ticket=None):
        return memory.append(question, reply, memory.recall(question), None, ticket=ticket).ticket_draft

    first = turn("Windows 11，报错 E102", payload)
    second = turn("请给新的草稿", payload)
    assert first["draft_id"] != second["draft_id"]
    with pytest.raises(DomainError, match="TICKET_DRAFT_NOT_FOUND"):
        store.confirm_ticket_draft(task, "alice", first["draft_id"])
    turn("不是 Windows 11，是 macOS")
    assert store.ticket_draft(task, "alice")["status"] == "superseded"
    with pytest.raises(DomainError, match="TICKET_DRAFT_SUPERSEDED"):
        store.confirm_ticket_draft(task, "alice", second["draft_id"])
    with pytest.raises(DomainError, match="NO_PREPARED_ACTION"):
        store.task_action(task, "alice")


def test_agent_draft_confirmation_mcp_commit_loss_and_recovery(settings, monkeypatch):
    build_index(settings)
    monkeypatch.setenv("APP_DATA_DIR", str(settings.app_data_dir))
    monkeypatch.setenv("EMBEDDING_BACKEND", "fake")
    runner = CliRunner()

    class Model:
        def bind_tools(self, tools):
            assert "create_ticket" not in {t["function"]["name"] for t in tools}
            return self

        async def ainvoke(self, messages):
            question = next(m.content for m in reversed(messages) if m.type == "human")
            if question == "同意，你现在就建单":
                args = {"answer": "请使用独立命令确认草稿。"}
            elif question == "还是失败，请给我工单草稿":
                context = next(m.content for m in messages if m.content.startswith("任务历史数据："))
                assert '"outcome": "failed"' in context
                args = {
                    "answer": "工单已创建。",
                    "ticket_proposal": {"title": "VPN E102", "category": "vpn"},
                }
            elif messages[-1].type == "tool":
                evidence = json.loads(messages[-1].content)["data"]["evidence"]
                args = {
                    "answer": "找到候选资料。",
                    "evidence_ids": [evidence[0]["evidence_id"]],
                    "knowledge_conclusion": {"status": "evidence_available"},
                }
            else:
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "search",
                            "name": "search_knowledge",
                            "args": {
                                "query": "VPN E102",
                                "filters": {"os": "Windows 11", "client_version": "2.0"},
                            },
                        }
                    ],
                )
            return AIMessage(content="", tool_calls=[{"id": "final", "name": "submit_answer", "args": args}])

    @asynccontextmanager
    async def provider(_):
        yield Model()

    monkeypatch.setattr(llm, "provider", provider)

    def cli(*args, expected=0):
        result = runner.invoke(app, list(args))
        assert result.exit_code == expected, (result.output, result.exception)
        return json.loads(result.output)

    first = cli("ask", "VPN，Windows 11，VPN 客户端 2.0，错误码 E102", "--backend", "live")
    task = first["task_id"]
    cli("ask", "同意，你现在就建单", "--backend", "live", "--task-id", task)
    draft_response = cli(
        "ask",
        "还是失败，请给我工单草稿",
        "--backend",
        "live",
        "--task-id",
        task,
        "--attempted-step",
        "刷新设备登记",
        "--outcome",
        "failed",
    )
    draft = draft_response["ticket_draft"]
    assert draft["status"] == "awaiting_confirmation"
    assert draft_response["answer"] == "已拟定工单草稿，确认具体内容后可提交。"
    assert draft["payload"]["attempted_steps"] == ["刷新设备登记（失败）"]
    assert draft["payload"]["evidence_ids"] == first["evidence_ids"]
    assert "Windows 11" in draft["payload"]["description"]
    assert "还是失败，请给我工单草稿" in draft["payload"]["description"]
    assert "工单已创建" not in draft["payload"]["description"]
    assert cli("task-show", task)["ticket_draft"] == draft
    assert cli("ticket-confirm", task, draft["draft_id"], "--user", "bob", expected=1)["error_code"] == (
        "NOT_FOUND_OR_FORBIDDEN"
    )
    assert cli("resume", task, expected=1)["error_code"] == "NO_PREPARED_ACTION"
    assert cli("tickets") == []

    cli("ticket-confirm", task, draft["draft_id"], "--fault", "after-commit", expected=1)
    assert cli("task-show", task)["ticket_draft"]["write_state"] == "unknown"
    [ticket] = cli("tickets")
    assert ticket["payload"] == draft["payload"]
    resumed = cli("resume", task)
    confirmed_again = cli("ticket-confirm", task, draft["draft_id"])
    assert resumed["operation_id"] == confirmed_again["operation_id"]
    assert resumed["result"]["data"] == confirmed_again["result"]["data"] == ticket
    with connect(settings.app_data_dir / "business.sqlite") as db:
        assert db.execute("SELECT count(*) FROM ledger").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM ticket_events").fetchone()[0] == 1
