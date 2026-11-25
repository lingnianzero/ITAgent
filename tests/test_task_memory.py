import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager

from langchain_core.messages import AIMessage

from it_helpdesk import llm
from it_helpdesk.retrieval import build_index
from it_helpdesk.storage import TaskStore, task_lock
from it_helpdesk.task_memory import (
    RECENT_TURNS,
    AttemptOutcome,
    ReportedAttempt,
    TaskMemory,
    TaskRecall,
    update_context,
)


def test_fact_projection_outlives_recent_turns_and_reset_keeps_old_history(settings):
    directory = settings.app_data_dir
    task_id = TaskStore(directory).new_task("alice")["task_id"]
    memory = TaskMemory(directory, task_id, "alice")
    reply = {"backend": "live", "answer": "建议刷新设备登记。", "evidence_ids": ["past-evidence"]}
    with task_lock(directory, task_id):
        for question in ["VPN，Windows 11，错误码 E102", *["还需要确认什么？"] * RECENT_TURNS]:
            memory.append(question, reply, memory.recall(question), None)
        recall = memory.recall("还是不行")
        assert recall.user_facts == {"os": ["Windows 11"], "error_code": ["E102"]}
        assert len(recall.recent_turns) == RECENT_TURNS
        assert recall.first_question == "VPN，Windows 11，错误码 E102"
        assert recall.reported_attempts == []
        assert "past-evidence" not in json.dumps(recall.prompt_data())
        reset = memory.recall("VPN 还是连不上", reset=True)
        assert reset.context_revision == 2
        assert reset.user_facts == {} and reset.recent_turns == []
        assert memory.recall().context_revision == 1


def test_context_normalizes_supported_system_names_and_keeps_multi_value_reports_ambiguous():
    windows = {"os": ["Windows 11"], "client_version": ["2.0"]}
    assert update_context(windows, "windows 11 还是连不上", False) == (windows, False)
    assert update_context(windows, "Windows 11 或 macos，还没确认", False) == (
        {"os": ["Windows 11", "macOS"], "client_version": ["2.0"]},
        False,
    )
    assert update_context(windows, "不是 windows 11，是 macos", False) == ({"os": ["macOS"]}, True)
    assert update_context(windows, "客户端可能是 1.0 或 2.0", False) == (
        {"os": ["Windows 11"], "client_version": ["1.0", "2.0"]},
        False,
    )


def test_short_clarification_reply_uses_persisted_question_scope(settings):
    directory = settings.app_data_dir
    task_id = TaskStore(directory).new_task("alice")["task_id"]
    memory = TaskMemory(directory, task_id, "alice")
    question = "Windows 11 上 VPN 报错 E102"
    reply = {
        "backend": "live",
        "answer": "请确认客户端版本。",
        "answer_kind": "clarification",
        "clarification_fields": ["client_version"],
        "evidence_ids": [],
    }
    with task_lock(directory, task_id):
        memory.append(question, reply, memory.recall(question), None)
        memory = TaskMemory(directory, task_id, "alice")
        recall = memory.recall("2.0")
        assert recall.user_facts == {"os": ["Windows 11"], "error_code": ["E102"], "client_version": ["2.0"]}
        assert "client_version" not in memory.recall("2.0 或 1.0").user_facts
        assert not memory.recall("2.0", reset=True).user_facts
        memory.append("2.0", {**reply, "answer_kind": "answer", "clarification_fields": []}, recall, None)
        assert memory.recall("1.0").user_facts["client_version"] == ["2.0"]


async def test_live_ask_consumes_memory_as_context_and_rejects_historical_citations(settings, monkeypatch):
    directory = settings.app_data_dir
    task_id = TaskStore(directory).new_task("alice")["task_id"]
    memory = TaskMemory(directory, task_id, "alice")
    question = "VPN，Windows 11，客户端 2.0，报错 E102"
    attempt = ReportedAttempt("刷新设备登记", AttemptOutcome.failed)
    with task_lock(directory, task_id):
        memory.append(
            question,
            {"backend": "live", "answer": "可以试试刷新设备登记。", "evidence_ids": ["old-evidence"]},
            memory.recall(question),
            None,
        )
        recall = memory.recall("还是连不上", attempt=attempt)

    class Model:
        requests = 0

        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            self.requests += 1
            history = next(m.content for m in messages if m.content.startswith("任务历史数据："))
            assert "刷新设备登记" in history and '"failed"' in history
            assert "old-evidence" not in history
            catalog_text = next(m.content for m in messages if m.content.startswith("程序事实账本"))
            catalog = json.loads(catalog_text.split("：", 1)[1])
            assert {row["field"]: row["value"] for row in catalog}["os"] == "Windows 11"
            assert messages[3].type == "human" and messages[4].content == "还是连不上"
            evidence = ["old-evidence"] if self.requests == 1 else []
            if self.requests == 2:
                assert json.loads(messages[-1].content)["error_code"] == "INVALID_ANSWER_OR_CITATION"
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": f"answer-{self.requests}",
                        "name": "submit_answer",
                        "args": {"answer": "请确认是否仍报 E102。", "evidence_ids": evidence},
                    }
                ],
            )

    class Tools:
        def model_tools(self):
            return []

    @asynccontextmanager
    async def provider(_):
        yield Model()

    monkeypatch.setattr(llm, "provider", provider)
    result = await llm.ask(settings, Tools(), "还是连不上", backend="live", recall=recall, max_calls=2)
    assert result["calls_used"] == 2 and result["evidence_ids"] == []


async def test_switched_device_cannot_read_account_inventory(settings, monkeypatch):
    class Tools:
        schemas = {"get_my_devices": None, "search_knowledge": None}

        def model_tools(self):
            return [{"function": {"name": name}} for name in self.schemas]

    class Model:
        def bind_tools(self, tools):
            assert [tool["function"]["name"] for tool in tools] == ["search_knowledge", "submit_answer"]
            return self

        async def ainvoke(self, messages):
            if messages[-1].type == "tool":
                assert json.loads(messages[-1].content)["error_code"] == "TOOL_NOT_ALLOWED"
                name, args = "submit_answer", {"answer": "当前记录为 macOS，版本未知。", "evidence_ids": []}
            else:
                name, args = "get_my_devices", {}
            return AIMessage(content="", tool_calls=[{"id": name, "name": name, "args": args}])

    @asynccontextmanager
    async def provider(_):
        yield Model()

    monkeypatch.setattr(llm, "provider", provider)
    recall = TaskRecall(2, {"os": ["macOS"]}, None, [], [])
    result = await llm.ask(settings, Tools(), "请复述记录", backend="live", recall=recall, max_calls=2)
    assert result["calls_used"] == 2 and "macOS" in result["answer"]


def test_cli_memory_survives_separate_processes_and_switches_device(settings):
    build_index(settings)
    env = {**os.environ, "APP_DATA_DIR": str(settings.app_data_dir), "EMBEDDING_BACKEND": "fake"}

    def cli(*args, expected=0):
        result = subprocess.run(
            [sys.executable, "-m", "it_helpdesk.cli", *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert result.returncode == expected, (result.stdout, result.stderr)
        return json.loads(result.stdout)

    first = cli("ask", "VPN，Windows 11，客户端 2.0，报错 E102")
    task_id = first["task_id"]
    assert first["evidence_ids"]
    follow_up = cli(
        "ask",
        "还是连不上",
        "--task-id",
        task_id,
        "--attempted-step",
        "刷新设备登记",
        "--outcome",
        "failed",
    )
    assert follow_up["thread_id"] == first["thread_id"] and follow_up["evidence_ids"]
    snapshot = cli("task-show", task_id)
    assert snapshot["user_facts"]["client_version"] == ["2.0"]
    assert snapshot["reported_attempts"] == [{"step": "刷新设备登记", "outcome": "failed"}]
    assert snapshot["recent_turns"][0]["reported_attempt"] is None
    assert cli("task-show", task_id, "--user", "bob", expected=1)["error_code"] == "NOT_FOUND_OR_FORBIDDEN"
    assert cli("ask", "继续", "--task-id", task_id, "--user", "bob", expected=1)["error_code"] == (
        "NOT_FOUND_OR_FORBIDDEN"
    )
    changed = cli("ask", "不是 Windows 11，是 macOS，这台的 VPN 也连不上", "--task-id", task_id)
    assert changed["task_id"] == task_id
    snapshot = cli("task-show", task_id)
    assert snapshot["context_revision"] == 2
    assert snapshot["user_facts"] == {"os": ["macOS"]}
    assert snapshot["reported_attempts"] == []
    assert [turn["turn_id"] for turn in snapshot["recent_turns"]] == [changed["turn_id"]]
    assert cli("tickets") == []
