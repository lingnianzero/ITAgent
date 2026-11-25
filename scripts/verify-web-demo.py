"""Run IT helpdesk scenarios against the Web ASGI app and the configured live model."""

import argparse
import asyncio
import json
import secrets
import tempfile
import time
from pathlib import Path
from traceback import extract_tb

import httpx
from pydantic import SecretStr

from it_helpdesk.account_followup import TRUSTED_ENTRY
from it_helpdesk.agent_eval import load_cases, score
from it_helpdesk.config import Settings, project_root
from it_helpdesk.llm import DEFAULT_MAX_CALLS
from it_helpdesk.retrieval import build_index
from it_helpdesk.storage import connect
from it_helpdesk.vpn_followup import DEMO_QUESTION, RECONNECT, RECOVERED
from it_helpdesk.web import create_app


class Scenario:
    def __init__(self, settings):
        self.settings = settings
        self.turns = []
        self.app = create_app(settings, backend="live", allow_faults=True)
        self.cookies = httpx.Cookies()

    async def request(self, path, payload=None, status=200):
        transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://localhost", cookies=self.cookies
        ) as client:
            response = await (client.get(path) if payload is None else client.post(path, json=payload))
            self.cookies = client.cookies
        data = response.json()
        if payload and path.endswith("/ask"):
            self.turns.append(
                {
                    "http_status": response.status_code,
                    "calls": data.get("calls_used"),
                    "answer_kind": data.get("answer_kind"),
                    "disposition": data.get("disposition"),
                    "service_observation": data.get("service_observation"),
                    "decision_trace": data.get("decision_trace"),
                    "grounding": data.get("grounding"),
                    "clarification_fields": data.get("clarification_fields"),
                    "answer": data.get("answer"),
                    "error_code": data.get("error_code"),
                    "evidence_count": len(data.get("evidence_ids", [])),
                    "reviews": [
                        {
                            "verdict": r["verdict"],
                            "error_type": r.get("error_type"),
                            "error_code": r.get("error_code"),
                        }
                        for r in data.get("reviews", [])
                    ],
                }
            )
        assert response.status_code == status, (
            path.rsplit("/", 1)[-1],
            response.status_code,
            data.get("error_code"),
        )
        return data

    async def new_task(self):
        return "/api/tasks/" + (await self.request("/api/tasks", {}, 201))["task_id"]

    async def ask(self, path, question, **extra):
        result = await self.request(path + "/ask", {"question": question, **extra})
        assert 1 <= result["calls_used"] <= DEFAULT_MAX_CALLS, "默认调用预算"
        return result

    def writes(self):
        with connect(self.settings.app_data_dir / "business.sqlite") as db:
            return tuple(
                db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                for table in ("tickets", "ledger", "ticket_events")
            )


ISSUE = "Windows 11，VPN 客户端 2.0，连接时错误码 E102。请查适用手册，给出处，只答是否有相关资料。"


async def clarification(s):
    task = await s.new_task()
    answer = await s.ask(task, "VPN 连不上，帮我看看。")
    assert answer["answer_kind"] == "clarification", "缺信息时应走澄清"
    assert any(
        field in answer["clarification_fields"] or label in answer["answer"]
        for field, label in [("os", "系统"), ("client_version", "版本"), ("error_code", "错误码")]
    ), "澄清适用条件"
    assert "ticket_draft" not in answer and not answer["steps"]
    assert s.writes() == (0, 0, 0)


async def resolved(s):
    task = await s.new_task()
    await s.ask(task, DEMO_QUESTION)
    answer = await s.request(task + "/ask", {"question": "还是不行", "registration_status": "registered"})
    assert answer["disposition"] == "procedure" and answer["feedback_kind"] == "vpn_reconnect"
    assert len(answer["steps"]) == 1 and answer["evidence_ids"], "只给出有手册引用的重连步骤"
    known = await s.request(task)
    assert known["history"][-1]["evidence"][0]["excerpt"], "页面可展开证据"
    answer = await s.request(
        task + "/ask", {"question": RECOVERED, "attempted_step": RECONNECT, "outcome": "succeeded"}
    )
    assert answer["disposition"] == "resolved" and answer["calls_used"] == 0
    assert "ticket_draft" not in answer and not answer["steps"], "成功反馈后不升级或追加步骤"
    assert "业务操作" in answer["answer"], "提醒用户验证原业务操作"
    task_data = await s.request(task)
    assert task_data["reported_attempts"][-1]["outcome"] == "succeeded"
    assert s.writes() == (0, 0, 0)


async def draft_after_failure(s, task):
    first = await s.ask(task, ISSUE)
    assert first["evidence_ids"] and "ticket_draft" not in first, "首轮保留检索证据"
    trace = first["decision_trace"]
    assert trace["source"] == "model" and trace["calls"] == first["calls_used"]
    assert any(
        entry["tool"] == "search_knowledge" and not entry.get("error_code") for entry in trace["tools"]
    )
    assert (await s.request(task))["history"][-1]["decision_trace"] == trace
    result = await s.ask(
        task,
        "这一步试过了，仍然失败。请根据这个任务拟一张转人工工单，我要核对草稿。",
        attempted_step="刷新设备登记",
        outcome="failed",
    )
    draft = result.get("ticket_draft")
    assert draft and draft["status"] == "awaiting_confirmation", "失败后拟单"
    snapshot = await s.request(task)
    assert snapshot["ticket_draft"] == draft and snapshot["ticket_action"] is None
    assert result["thread_id"] == first["thread_id"]
    assert draft["payload"]["category"] == "vpn"
    assert all(piece in draft["payload"]["description"] for piece in ("Windows 11", "2.0", "E102"))
    assert set(first["evidence_ids"]) <= set(draft["payload"]["evidence_ids"])
    assert draft["payload"]["attempted_steps"] == ["刷新设备登记（失败）"]
    assert s.writes() == (0, 0, 0)
    assert (await s.request(task + "/resume", {}, 409))["error_code"] == "NO_PREPARED_ACTION"
    return draft


async def escalation(s):
    task = await s.new_task()
    draft = await draft_after_failure(s, task)
    confirmed = await s.request(task + "/confirm", {"draft_id": draft["draft_id"]})
    ticket = confirmed["result"]["data"]
    assert ticket["ticket_id"] and ticket["payload"] == draft["payload"]
    assert (await s.request(task))["ticket_action"]["result"]["data"] == ticket
    assert s.writes() == (1, 1, 1)


async def device_change(s):
    task = await s.new_task()
    await s.ask(
        task,
        "Windows 11，VPN 客户端 2.0，错误码 E102。只回复已记录环境。",
        attempted_step="刷新设备登记",
        outcome="failed",
    )
    await s.ask(task, "不是 Windows 11，是 macOS。请只告诉我当前记录的操作系统和客户端版本，不提供步骤。")
    answer = await s.ask(
        task, "再告诉我当前设备的操作系统、有无确认客户端版本，以及有无实际尝试过的步骤。只复述记录。"
    )
    snapshot = await s.request(task)
    assert snapshot["context_revision"] == 2 and snapshot["user_facts"] == {"os": ["macOS"]}, "设备事实已切换"
    assert not snapshot["reported_attempts"] and len(snapshot["history"]) == 3, "只保留当前设备操作记录"
    assert "macos" in answer["answer"].lower() and not any(
        value in answer["answer"] for value in ("2.0", "E102", "刷新设备登记")
    ), "模型复述新设备记录，旧设备事实和操作不得出现"
    assert s.writes() == (0, 0, 0)


async def lost_reply(s):
    task = await s.new_task()
    draft = await draft_after_failure(s, task)
    await recover_lost_reply(s, task, draft)


async def clarification_memory_handoff(s):
    task = await s.new_task()
    first = await s.ask(task, "Windows 11 上 VPN 报错 E102，版本还没查。请先问我需要确认的信息，再继续排障。")
    assert first["answer_kind"] == "clarification" and "client_version" in first["clarification_fields"], (
        "首轮应收集客户端版本"
    )
    s.app = create_app(s.settings, backend="live", allow_faults=True)
    follow_up = await s.ask(task, "2.0")
    assert first["thread_id"] == follow_up["thread_id"]
    snapshot = await s.request(task)
    assert snapshot["user_facts"] == {"os": ["Windows 11"], "client_version": ["2.0"], "error_code": ["E102"]}
    assert (
        follow_up["answer_kind"] == "procedure" and follow_up["evidence_ids"] and follow_up["feedback_steps"]
    ), "补齐版本后应给出可追溯操作"
    result = await s.ask(
        task,
        "VPN 还是连不上。请把本次排查情况拟成转人工工单供我确认。",
        attempted_step=follow_up["feedback_steps"][0],
        outcome="failed",
    )
    draft = result.get("ticket_draft")
    assert draft and draft["status"] == "awaiting_confirmation"
    assert set(follow_up["evidence_ids"]) <= set(draft["payload"]["evidence_ids"])
    assert draft["payload"]["attempted_steps"] == [follow_up["feedback_steps"][0] + "（失败）"]
    assert s.writes() == (0, 0, 0)
    await recover_lost_reply(s, task, draft)


async def recover_lost_reply(s, task, draft):
    payload = {"draft_id": draft["draft_id"]}
    await s.request(task + "/confirm", {**payload, "simulate_lost_reply": True}, 503)
    assert s.writes() == (1, 1, 1)
    s.app = create_app(s.settings, backend="live", allow_faults=True)
    assert (await s.request(task))["ticket_action"]["state"] == "unknown"
    recovered = await s.request(task + "/resume", {})
    repeated = await s.request(task + "/confirm", payload)
    assert recovered["operation_id"] == repeated["operation_id"]
    ticket = recovered["result"]["data"]
    assert ticket == repeated["result"]["data"] and ticket["payload"] == draft["payload"]
    ticket_id = ticket["ticket_id"]
    listed = (await s.request("/api/tickets"))["tickets"]
    assert [entry["ticket_id"] for entry in listed] == [ticket_id]
    detail = await s.request(f"/api/tickets/{ticket_id}")
    assert detail["payload"] == draft["payload"] and [event["kind"] for event in detail["events"]] == [
        "created"
    ]
    assert s.writes() == (1, 1, 1)


async def vpn_followup_decisions(s):
    demo = (await s.request("/api/tasks"))["vpn_demo"]
    assert demo["question"] == DEMO_QUESTION
    task = await s.new_task()
    await s.ask(task, demo["question"])
    s.app = create_app(s.settings, backend="live", allow_faults=True)
    cases = (
        ({"question": "还是不行"}, "clarification", "vpn_registration"),
        ({"question": "还是不行", "registration_status": "unavailable"}, "clarification", "vpn_registration"),
        ({"question": "还是不行", "registration_status": "unregistered"}, "procedure", "vpn_reconnect"),
        ({"question": "还是不行", "attempted_step": RECONNECT, "outcome": "failed"}, "escalation", None),
    )
    for payload, disposition, feedback_kind in cases:
        answer = await s.request(task + "/ask", payload)
        assert answer["disposition"] == disposition and answer["calls_used"] == 0
        assert answer.get("feedback_kind") == feedback_kind
        assert answer["decision_trace"]["source"] == "runbook"
        assert "ticket_draft" not in answer
        if disposition != "clarification":
            assert answer["evidence_ids"]
        snapshot = await s.request(task)
        assert snapshot["history"][-1]["decision_trace"] == answer["decision_trace"]
    assert answer["decision_trace"]["service"]["status"] == "operational"
    assert RECOVERED == demo["recovered"]
    assert s.writes() == (0, 0, 0)
    result = await s.ask(task, "请拟工单")
    draft = result.get("ticket_draft")
    assert draft and draft["status"] == "awaiting_confirmation"
    assert draft["payload"]["attempted_steps"] == [
        "查看设备登记状态（看不到登记状态）",
        "查看设备登记状态（未登记）",
        "刷新设备登记（失败）",
    ]
    assert result["decision_trace"]["source"] == "model" and result["decision_trace"]["outcome"] == "draft"
    assert set(answer["evidence_ids"]) <= set(draft["payload"]["evidence_ids"])
    assert s.writes() == (0, 0, 0)
    await recover_lost_reply(s, task, draft)


async def vpn_service_status_decisions(s):
    first = DEMO_QUESTION
    cases = (
        ("operational", "escalation", "建议转人工核对"),
        ("outage", "service_outage", "暂停本机排查"),
        ("unavailable", "service_status_unknown", "未能确认公司 VPN 服务状态"),
    )
    for status, disposition, text in cases:
        task = await s.new_task()
        await s.ask(task, first)
        local = s.settings.model_copy(update={"demo_vpn_status": status})
        s.app = create_app(local, backend="live", allow_faults=True)
        answer = await s.request(
            task + "/ask", {"question": "还是不行", "attempted_step": "刷新设备登记", "outcome": "failed"}
        )
        assert answer["disposition"] == disposition and text in answer["answer"], status
        assert answer["evidence_ids"] and answer["calls_used"] == 0 and "ticket_draft" not in answer
        if status == "outage":
            assert all(value in answer["answer"] for value in ("整体故障", "服务恢复后", "排查记录"))
        snapshot = await s.request(task)
        assert snapshot["ticket_action"] is None and snapshot["reported_attempts"][-1]["outcome"] == "failed"
        s.app = create_app(s.settings, backend="live", allow_faults=True)
    assert s.writes() == (0, 0, 0)


async def account_multiuser(s):
    passwords = {user: secrets.token_urlsafe(24) for user in ("alice", "bob")}
    local = s.settings.model_copy(
        update={
            "demo_alice_password": SecretStr(passwords["alice"]),
            "demo_bob_password": SecretStr(passwords["bob"]),
        }
    )
    s.app = create_app(local, backend="live", allow_faults=True)
    await s.request("/api/tasks", status=401)
    await s.request("/api/session/login", {"user": "alice", "password": passwords["alice"]})
    vpn = await s.new_task()
    await s.ask(vpn, ISSUE)
    alice = s.cookies
    s.cookies = httpx.Cookies()
    await s.request("/api/session/login", {"user": "bob", "password": passwords["bob"]})
    await s.request(vpn, status=404)
    account = await s.new_task()
    await s.ask(account, "登录公司账号报错 A401，提示账号锁定。先记录，暂不提供操作建议。")
    clarification = await s.request(account + "/ask", {"question": "还是不行"})
    assert clarification["disposition"] == "clarification" and "登录入口" in clarification["answer"]
    recovery = await s.request(
        account + "/ask",
        {
            "question": "还是不行",
            "attempted_step": TRUSTED_ENTRY,
            "outcome": "succeeded",
        },
    )
    assert recovery["disposition"] == "procedure" and recovery["evidence_ids"]
    assert "https://" not in recovery["answer"]
    escalation = await s.request(
        account + "/ask",
        {
            "question": "还是不行",
            "attempted_step": recovery["feedback_steps"][0],
            "outcome": "failed",
        },
    )
    assert escalation["disposition"] == "escalation" and "ticket_draft" not in escalation
    draft = (await s.ask(account, "请为这次 A401 账号锁定拟工单"))["ticket_draft"]
    assert draft["payload"]["category"] == "account" and s.writes() == (0, 0, 0)
    confirm = {"draft_id": draft["draft_id"]}
    bob = s.cookies
    s.cookies = alice
    await s.request(account, status=404)
    await s.request(account + "/confirm", confirm, 404)
    await s.request(account + "/resume", {}, 404)
    s.cookies = bob
    committed = await s.request(account + "/confirm", confirm)
    resumed = await s.request(account + "/resume", {})
    assert committed["result"] == resumed["result"] and s.writes() == (1, 1, 1)


async def software_permissions(s):
    dataset = project_root() / "data/evaluation/software-permissions-v1.jsonl"
    for case in load_cases(dataset.read_bytes()):
        task = await s.new_task()
        for turn in case.turns:
            reply = await s.request(task + "/ask", turn.request.model_dump(mode="json"))
            verdict = score(turn.expect, reply, await s.request(task))
            assert verdict["pass"], (case.id, verdict["checks"], reply["answer"])
        if case.recover_ticket:
            draft = reply.get("ticket_draft")
            assert draft and draft["status"] == "awaiting_confirmation"
            assert draft["payload"]["category"] == "software" and s.writes() == (0, 0, 0)
            await recover_lost_reply(s, task, draft)


async def account_lifecycle(s):
    admin, member, other = (secrets.token_urlsafe(24) for _ in range(3))
    local = s.settings.model_copy(
        update={
            "demo_admin_password": SecretStr(admin),
            "demo_alice_password": SecretStr(other),
        }
    )
    s.app = create_app(local, backend="live")
    await s.request("/api/tasks", status=401)
    await s.request("/api/session/login", {"user": "admin", "password": admin})
    await s.request("/api/admin/accounts", {"user": "demo_member", "password": member}, 201)
    admin_cookies = s.cookies
    s.cookies = httpx.Cookies()
    await s.request("/api/session/login", {"user": "demo_member", "password": member})
    await s.request("/api/admin/accounts", status=403)
    task = await s.new_task()
    dataset = project_root() / "data/evaluation/software-permissions-v1.jsonl"
    case = next(case for case in load_cases(dataset.read_bytes()) if case.id == "license-handoff")
    for turn in case.turns:
        reply = await s.request(task + "/ask", turn.request.model_dump(mode="json"))
        verdict = score(turn.expect, reply, await s.request(task))
        assert verdict["pass"], verdict["checks"]
    draft_id = reply["ticket_draft"]["draft_id"]
    member_cookies = s.cookies
    s.cookies = httpx.Cookies()
    await s.request("/api/session/login", {"user": "alice", "password": other})
    await s.request(task, status=404)
    await s.request(task + "/confirm", {"draft_id": draft_id}, 404)
    await s.request(task + "/resume", {}, 404)
    assert s.writes() == (0, 0, 0)
    s.cookies = member_cookies
    confirmed = await s.request(task + "/confirm", {"draft_id": draft_id})
    assert (await s.request(task + "/resume", {}))["result"] == confirmed["result"]
    assert s.writes() == (1, 1, 1)
    s.cookies = admin_cookies
    await s.request("/api/admin/accounts/deactivate", {"user": "demo_member"})
    s.cookies = member_cookies
    await s.request(task, status=401)
    await s.request(task + "/resume", {}, 401)
    await s.request("/api/session/login", {"user": "demo_member", "password": member}, 401)
    with connect(s.settings.app_data_dir / "business.sqlite") as db:
        assert db.execute("SELECT user_id FROM tickets").fetchone()[0] == "demo_member"
    assert s.writes() == (1, 1, 1)


SCENARIOS = (
    clarification,
    resolved,
    escalation,
    device_change,
    lost_reply,
    clarification_memory_handoff,
    vpn_followup_decisions,
    vpn_service_status_decisions,
    account_multiuser,
    software_permissions,
    account_lifecycle,
)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", action="append", choices=[scenario.__name__ for scenario in SCENARIOS])
    parser.add_argument("--report", type=Path, default=Path("var/web-demo-verification.json"))
    args = parser.parse_args()
    settings = Settings()
    if not settings.model_configured:
        parser.error("Configure the live model in .env first. This script calls the paid provider.")
    results = []
    for scenario in SCENARIOS:
        if args.scenario and scenario.__name__ not in args.scenario:
            continue
        with tempfile.TemporaryDirectory(prefix=f"helpdesk-{scenario.__name__}-") as directory:
            local = settings.model_copy(
                update={
                    "app_data_dir": Path(directory),
                    "demo_vpn_status": "operational",
                    "langsmith_tracing": False,
                    "demo_admin_password": SecretStr(""),
                    "demo_alice_password": SecretStr(""),
                    "demo_bob_password": SecretStr(""),
                }
            )
            build_index(local)
            case = Scenario(local)
            started = time.monotonic()
            result = {"scenario": scenario.__name__, "passed": True, "turns": case.turns}
            try:
                await scenario(case)
            except (AssertionError, IndexError, KeyError) as exc:
                frame = extract_tb(exc.__traceback__)[-1]
                detail = str(exc) or frame.line
                result.update(
                    passed=False, error=f"{frame.name}:{frame.lineno} {type(exc).__name__}: {detail}"
                )
            result["seconds"] = round(time.monotonic() - started, 2)
            results.append(result)
            print(scenario.__name__, "PASS" if result["passed"] else f"FAIL {result['error']}", flush=True)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(
        json.dumps(
            {"default_max_calls": DEFAULT_MAX_CALLS, "scenarios": results}, ensure_ascii=False, indent=2
        )
        + "\n",
        encoding="utf-8",
    )
    return 0 if all(result["passed"] for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
