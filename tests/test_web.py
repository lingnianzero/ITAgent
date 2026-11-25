import asyncio
from contextlib import asynccontextmanager

import httpx

from it_helpdesk import helpdesk, web
from it_helpdesk.contracts import DomainError
from it_helpdesk.llm import DEFAULT_MAX_CALLS
from it_helpdesk.retrieval import build_index
from it_helpdesk.storage import connect
from it_helpdesk.web import create_app


async def test_regenerate_replaces_latest_turn_and_draft_atomically(settings, monkeypatch):
    @asynccontextmanager
    async def tools(*args):
        yield None

    calls = []
    fail = False

    async def model(settings, tools, question, *, backend, max_calls, recall, evaluation_mode=None):
        if fail:
            raise DomainError("MODEL_BUDGET_EXHAUSTED")
        calls.append((question, recall))
        reply = {"backend": "live", "answer": f"回复 {len(calls)}", "evidence_ids": [f"e{len(calls)}"]}
        if len(calls) in {2, 3}:
            reply["ticket_proposal"] = {"title": f"VPN {len(calls)}", "category": "vpn"}
        return reply

    monkeypatch.setattr(helpdesk, "MCPTools", tools)
    monkeypatch.setattr(helpdesk, "ask", model)
    transport = httpx.ASGITransport(app=create_app(settings, backend="live"))
    async with httpx.AsyncClient(base_url="http://localhost", transport=transport) as browser:
        created = await browser.post("/api/tasks", json={})
        path = "/api/tasks/" + created.json()["task_id"]
        first = (await browser.post(path + "/ask", json={"question": "Windows 11 客户端 2.0"})).json()
        request = {
            "question": "是 macOS，VPN 还是失败",
            "reset_context": True,
            "attempted_step": "重新连接",
            "outcome": "failed",
        }
        original = (await browser.post(path + "/ask", json=request)).json()
        original_id = original["turn_id"]
        snapshot = (await browser.get(path)).json()
        assert snapshot["context_revision"] == 2
        assert (
            await browser.post(path + "/regenerate", json={"turn_id": first["turn_id"]})
        ).status_code == 409

        fail = True
        response = await browser.post(path + "/regenerate", json={"turn_id": original_id})
        assert response.status_code == 503
        assert (await browser.get(path)).json() == snapshot

        fail = False
        regenerated = (await browser.post(path + "/regenerate", json={"turn_id": original_id})).json()
        assert calls[1] == calls[2]
        assert regenerated["turn_id"] != original_id
        assert regenerated["ticket_draft"]["draft_id"] != original["ticket_draft"]["draft_id"]
        assert (await browser.post(path + "/regenerate", json={"turn_id": original_id})).status_code == 409
        old_confirmation = await browser.post(
            path + "/confirm", json={"draft_id": original["ticket_draft"]["draft_id"]}
        )
        assert old_confirmation.json()["error_code"] == "TICKET_DRAFT_NOT_FOUND"

        latest = (await browser.post(path + "/regenerate", json={"turn_id": regenerated["turn_id"]})).json()
        assert "ticket_draft" not in latest
        after = (await browser.get(path)).json()
        assert "ticket_draft" not in after and after["ticket_action"] is None
        assert after["context_revision"] == 2 and after["user_facts"] == snapshot["user_facts"]
        assert after["reported_attempts"] == [{"step": "重新连接", "outcome": "failed"}]
        assert [turn["turn_id"] for turn in after["history"]] == [first["turn_id"], latest["turn_id"]]
        assert after["history"][-1]["answer"] == "回复 4"
        assert after["history"][-1]["evidence_ids"] == ["e4"]

        edit = {
            "turn_id": first["turn_id"],
            "latest_turn_id": latest["turn_id"],
            "question": "macOS，VPN 错误码 E201",
        }
        stale = await browser.post(path + "/regenerate", json={**edit, "latest_turn_id": original_id})
        assert stale.status_code == 409
        fail = True
        failed = await browser.post(path + "/regenerate", json=edit)
        assert failed.status_code == 503 and (await browser.get(path)).json() == after

        fail = False
        edited = await browser.post(path + "/regenerate", json=edit)
        assert edited.status_code == 200
        question, edited_recall = calls[-1]
        assert question == edit["question"]
        assert edited_recall.recent_turns == [] and edited_recall.reported_attempts == []
        final = (await browser.get(path)).json()
        assert final["user_facts"] == {"os": ["macOS"], "error_code": ["E201"]}
        assert final["context_revision"] == 1
        assert [turn["question"] for turn in final["history"]] == [edit["question"]]
        assert final["history"][0]["answer"] == "回复 5"


async def test_web_ask_timeout_cancels_unfinished_turn(settings, monkeypatch):
    cancelled = asyncio.Event()

    async def slow_ask(self, *args, **kwargs):
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    monkeypatch.setattr(helpdesk.Helpdesk, "ask", slow_ask)
    monkeypatch.setattr(web, "ASK_TIMEOUT_SECONDS", 0.01)
    transport = httpx.ASGITransport(app=create_app(settings, backend="fake"))
    async with httpx.AsyncClient(base_url="http://localhost", transport=transport) as browser:
        created = await browser.post("/api/tasks", json={})
        path = "/api/tasks/" + created.json()["task_id"]
        response = await browser.post(path + "/ask", json={"question": "VPN 连不上"})
        assert response.status_code == 504 and response.json()["error_code"] == "TASK_TIMEOUT"
        assert cancelled.is_set()
        assert (await browser.get(path)).json()["history"] == []


async def test_web_persists_citations_confirms_draft_and_recovers(settings, monkeypatch):
    build_index(settings)
    original = helpdesk.ask

    async def model(settings, tools, question, *, backend, max_calls, recall, evaluation_mode=None):
        assert backend == "live" and max_calls == DEFAULT_MAX_CALLS
        if not recall.recent_turns:
            return await original(settings, tools, question, backend="fake", recall=recall)
        if recall.reported_attempts:
            return {
                "backend": "live",
                "answer": "暂未建单",
                "evidence_ids": [],
                "ticket_proposal": {"title": "VPN E102", "category": "vpn"},
            }
        return {"backend": "live", "answer": "请先核对系统。", "evidence_ids": []}

    monkeypatch.setattr(helpdesk, "ask", model)

    def client(faults=False):
        app = create_app(settings, backend="live", allow_faults=faults)
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        return httpx.AsyncClient(base_url="http://localhost", transport=transport)

    async with client(faults=True) as browser:
        assert "IT 服务台" in (await browser.get("/")).text
        assert (await browser.get("/assets/app.js")).status_code == 200
        assert (
            await browser.post("/api/tasks", json={}, headers={"origin": "http://other"})
        ).status_code == 403
        created = await browser.post("/api/tasks", json={})
        assert created.status_code == 201
        path = "/api/tasks/" + created.json()["task_id"]
        assert (await browser.post(path + "/ask", json={"question": " "})).status_code == 422
        first = await browser.post(
            path + "/ask", json={"question": "VPN Windows 11，客户端 2.0，错误码 E102"}
        )
        assert first.status_code == 200
        elapsed = first.json()["elapsed_seconds"]
        assert elapsed > 0
        result = await browser.post(
            path + "/ask",
            json={
                "question": "还是失败，给我草稿",
                "attempted_step": "刷新设备登记",
                "outcome": "failed",
            },
        )
        draft = result.json()["ticket_draft"]
        snapshot = (await browser.get(path)).json()
        assert snapshot["history"][0]["evidence"][0]["excerpt"]
        assert snapshot["history"][0]["elapsed_seconds"] == elapsed
        assert snapshot["ticket_draft"]["draft_id"] == draft["draft_id"] and snapshot["ticket_action"] is None
        assert (await browser.get("/api/tickets")).json() == {"tickets": []}
        assert (await browser.post(path + "/resume", json={})).status_code == 409
        response = await browser.post(
            path + "/confirm",
            json={
                "draft_id": draft["draft_id"],
                "simulate_lost_reply": True,
            },
        )
        assert response.status_code == 503 and response.json()["error_code"] == "REQUEST_FAILED"
    async with client() as browser:
        snapshot = (await browser.get(path)).json()
        assert snapshot["history"][0]["elapsed_seconds"] == elapsed
        assert snapshot["ticket_action"]["state"] == "unknown"
        response = await browser.post(path + "/resume", json={})
        assert response.status_code == 200
        ticket = response.json()["result"]["data"]
        assert ticket["payload"] == draft["payload"]
        listed = (await browser.get("/api/tickets")).json()["tickets"]
        assert listed == [
            {"ticket_id": ticket["ticket_id"], "status": "open", "title": "VPN E102", "category": "vpn"}
        ]
        detail = (await browser.get(f"/api/tickets/{ticket['ticket_id']}")).json()
        assert detail["payload"] == draft["payload"]
        assert [event["kind"] for event in detail["events"]] == ["created"]
        restored = (await browser.get(path)).json()
        assert restored["ticket_action"]["result"]["data"]["ticket_id"] == ticket["ticket_id"]
        blocked = await browser.post(path + "/regenerate", json={"turn_id": result.json()["turn_id"]})
        assert blocked.status_code == 409 and blocked.json()["error_code"] == "TURN_ALREADY_AUTHORIZED"
        edit_before_confirmation = await browser.post(
            path + "/regenerate",
            json={
                "turn_id": first.json()["turn_id"],
                "latest_turn_id": result.json()["turn_id"],
                "question": "请查 VPN 错误码 E201",
            },
        )
        assert edit_before_confirmation.json()["error_code"] == "TURN_ALREADY_AUTHORIZED"
    with connect(settings.app_data_dir / "business.sqlite") as db:
        assert db.execute("SELECT count(*) FROM tickets").fetchone()[0] == 1
