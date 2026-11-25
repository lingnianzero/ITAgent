import httpx

from it_helpdesk.helpdesk import Helpdesk
from it_helpdesk.retrieval import build_index
from it_helpdesk.storage import connect
from it_helpdesk.task_memory import AttemptOutcome, ReportedAttempt, TaskMemory
from it_helpdesk.vpn_followup import DEMO_QUESTION, RECONNECT, RECOVERED, Route, route_followup
from it_helpdesk.web import create_app

INITIAL = "这是新换的 Windows 11 电脑，VPN 客户端 2.0，报错 E102。"
REPLY = {"backend": "fake", "answer": "已记录。", "evidence_ids": []}


def test_issue_changes_retire_attempts_when_the_original_error_returns(settings):
    directory = settings.app_data_dir
    task_id = Helpdesk(settings, "alice").new_task()["task_id"]
    memory = TaskMemory(directory, task_id, "alice")
    memory.append(INITIAL, REPLY, memory.recall(INITIAL), None)
    attempt = ReportedAttempt("刷新设备登记", AttemptOutcome.failed)
    recall = memory.recall("还是不行", attempt=attempt)
    memory.append("还是不行", REPLY, recall, attempt)
    assert route_followup("还是不行", memory.recall("还是不行")) == Route.check_service
    for question in ("现在报错 E201", "现在又报错 E102"):
        memory.append(question, REPLY, memory.recall(question), None)
    recall = TaskMemory(directory, task_id, "alice").recall("还是不行")
    assert recall.reported_attempts and not recall.current_issue_attempts
    assert route_followup("还是不行", recall) == Route.clarify
    assert route_followup("请拟工单", recall) is None


async def test_web_followup_routes_use_user_reported_progress_and_never_write(settings):
    build_index(settings)
    offline = create_app(settings, backend="fake")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=offline), base_url="http://localhost"
    ) as client:
        paths = []
        for _ in range(3):
            task = (await client.post("/api/tasks", json={})).json()
            path = "/api/tasks/" + task["task_id"]
            demo = (await client.get("/api/tasks")).json()["vpn_demo"]
            assert demo == {"question": DEMO_QUESTION, "reconnect_step": RECONNECT, "recovered": RECOVERED}
            assert (await client.post(path + "/ask", json={"question": demo["question"]})).is_success
            paths.append(path)
    live = create_app(settings, backend="live")
    feedback = [
        {},
        {"registration_status": "registered"},
        {"attempted_step": "刷新设备登记", "outcome": "failed"},
    ]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=live), base_url="http://localhost"
    ) as client:
        for path, extra, decision in zip(
            paths, feedback, ("clarification", "procedure", "escalation"), strict=True
        ):
            response = await client.post(path + "/ask", json={"question": "还是不行", **extra})
            assert response.is_success, response.text
            reply = response.json()
            assert reply["disposition"] == decision, reply
            assert reply["calls_used"] == 0 and "ticket_draft" not in reply
            snapshot = (await client.get(path)).json()
            assert snapshot["ticket_action"] is None
            trace = snapshot["history"][-1]["decision_trace"]
            assert trace["source"] == "runbook" and trace["calls"] == 0 and trace["outcome"] == decision
            if decision == "clarification":
                assert reply["feedback_kind"] == "vpn_registration"
            if decision == "procedure":
                assert reply["feedback_kind"] == "vpn_reconnect"
                assert snapshot["reported_attempts"][-1]["registration_status"] == "registered"
            if extra:
                assert reply["evidence"] and snapshot["history"][-1]["disposition"] == decision
            if decision == "escalation":
                assert reply["service_observation"]["is_mock"] is True
                assert "演示状态" in reply["answer"]
        success = await client.post(
            paths[1] + "/ask",
            json={"question": RECOVERED, "attempted_step": RECONNECT, "outcome": "succeeded"},
        )
        assert success.json()["disposition"] == "resolved" and "ticket_draft" not in success.json()
    with connect(settings.app_data_dir / "business.sqlite") as db:
        assert db.execute("SELECT count(*) FROM tickets").fetchone()[0] == 0


async def test_same_failed_refresh_branches_on_current_mcp_observation(settings):
    build_index(settings)
    attempt = ReportedAttempt("刷新设备登记", AttemptOutcome.failed)

    cases = (
        ("operational", "escalation", "建议转人工核对"),
        ("outage", "service_outage", "公司 VPN 服务存在整体故障"),
        ("unavailable", "service_status_unknown", "未能确认公司 VPN 服务状态"),
    )
    for status, disposition, expected in cases:
        task_id = Helpdesk(settings, "alice").new_task()["task_id"]
        memory = TaskMemory(settings.app_data_dir, task_id, "alice")
        memory.append(INITIAL, REPLY, memory.recall(INITIAL), None)
        memory.append("已试过刷新", REPLY, memory.recall("已试过刷新", attempt=attempt), attempt)
        settings.demo_vpn_status = status
        app = create_app(settings, backend="live")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost"
        ) as client:
            reply = (await client.post(f"/api/tasks/{task_id}/ask", json={"question": "还是不行"})).json()
            assert reply["disposition"] == disposition and expected in reply["answer"]
            assert not reply["feedback_steps"] and reply["calls_used"] == 0 and "ticket_draft" not in reply
            assert reply["evidence_ids"]
            observation = reply["service_observation"]
            if status == "unavailable":
                assert observation["status"] == "unknown"
                assert observation["error_code"] == "SERVICE_STATUS_UNAVAILABLE"
            else:
                assert observation == {"service": "vpn", "status": status, "is_mock": True}
            if status == "outage":
                assert all(text in reply["answer"] for text in ("演示", "暂停本机排查", "服务恢复后"))
                assert "工单" not in reply["answer"]
                assert any("状态恢复后" in item["excerpt"] for item in reply["evidence"])
            task = (await client.get(f"/api/tasks/{task_id}")).json()
            assert task["history"][-1]["service_observation"] == observation
            assert task["reported_attempts"] == [{"step": attempt.step, "outcome": "failed"}]
            assert task["ticket_action"] is None

    with connect(settings.app_data_dir / "business.sqlite") as db:
        assert db.execute("SELECT count(*) FROM tickets").fetchone()[0] == 0
