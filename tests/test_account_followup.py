import httpx
from pydantic import SecretStr

from it_helpdesk import helpdesk
from it_helpdesk.retrieval import build_index
from it_helpdesk.services import BusinessService
from it_helpdesk.web import create_app

ACCOUNT = "登录公司账号报错 A401，提示账号锁定。先记录，暂不提供操作建议。"
VPN = "这是新换的 Windows 11 电脑，VPN 客户端 2.0，报错 E102。"
ALICE = "alice-local-test-pass"
BOB = "bob-local-test-pass"


async def test_web_sessions_isolate_cross_domain_memory_draft_and_ticket(settings, monkeypatch):
    settings.demo_alice_password = SecretStr(ALICE)
    settings.demo_bob_password = SecretStr(BOB)
    build_index(settings)

    async def model(settings, tools, question, **kwargs):
        reply = {"backend": "live", "answer": "已记录。", "evidence_ids": []}
        if question == "请拟工单":
            reply["ticket_proposal"] = {"title": "账号锁定 A401", "category": "account"}
        return reply

    monkeypatch.setattr(helpdesk, "ask", model)
    transport = httpx.ASGITransport(app=create_app(settings, backend="live"))

    def client():
        return httpx.AsyncClient(transport=transport, base_url="http://localhost")

    async with client() as alice, client() as bob:
        assert (await alice.get("/api/tasks")).status_code == 401
        assert (
            await alice.post("/api/session/login", json={"user": "alice", "password": BOB})
        ).status_code == 401
        for browser, user, password in ((alice, "alice", ALICE), (bob, "bob", BOB)):
            login = await browser.post("/api/session/login", json={"user": user, "password": password})
            assert login.status_code == 200
            assert "httponly" in login.headers["set-cookie"].lower()
            assert "samesite=strict" in login.headers["set-cookie"].lower()

        async def task(browser, question):
            response = await browser.post("/api/tasks", json={})
            assert response.status_code == 201
            path = "/api/tasks/" + response.json()["task_id"]
            assert (await browser.post(path + "/ask", json={"question": question})).is_success
            return path

        alice_path = await task(alice, VPN)
        bob_path = await task(bob, ACCOUNT)
        for browser, own, other in ((alice, alice_path, bob_path), (bob, bob_path, alice_path)):
            rows = (await browser.get("/api/tasks")).json()["tasks"]
            assert [row["task_id"] for row in rows] == [own.rsplit("/", 1)[-1]]
            assert (await browser.get(other)).status_code == 404
            assert (await browser.post(other + "/ask", json={"question": "还是不行"})).status_code == 404

        clarification = (await bob.post(bob_path + "/ask", json={"question": "还是不行"})).json()
        entry = clarification["feedback_steps"][0]
        assert clarification["disposition"] == "clarification" and "登录入口" in clarification["answer"]
        response = await bob.post(
            bob_path + "/ask", json={"question": "还是不行", "attempted_step": entry, "outcome": "succeeded"}
        )
        recovery = response.json()
        assert recovery["disposition"] == "procedure" and recovery["evidence_ids"]
        assert "https://" not in recovery["answer"]
        response = await bob.post(
            bob_path + "/ask",
            json={
                "question": "还是不行",
                "attempted_step": recovery["feedback_steps"][0],
                "outcome": "failed",
            },
        )
        escalation = response.json()
        assert escalation["disposition"] == "escalation" and "ticket_draft" not in escalation
        draft_response = await bob.post(bob_path + "/ask", json={"question": "请拟工单"})
        draft = draft_response.json()["ticket_draft"]
        confirm = {"draft_id": draft["draft_id"]}
        assert "尝试自助恢复（失败）" in draft["payload"]["attempted_steps"]
        assert (await alice.post(bob_path + "/confirm", json=confirm)).status_code == 404
        assert (await alice.post(bob_path + "/resume", json={})).status_code == 404
        assert BusinessService(settings.app_data_dir, "bob").list_tickets() == []
        confirmed = await bob.post(bob_path + "/confirm", json=confirm)
        assert confirmed.is_success, confirmed.text
        ticket_id = confirmed.json()["result"]["data"]["ticket_id"]
        assert (await alice.get("/api/tickets")).json() == {"tickets": []}
        assert (await alice.get(f"/api/tickets/{ticket_id}")).status_code == 404
        assert (await bob.get(f"/api/tickets/{ticket_id}")).json()["ticket_id"] == ticket_id
        resumed = await bob.post(bob_path + "/resume", json={})
        assert resumed.json()["result"] == confirmed.json()["result"]
        assert (await alice.get(bob_path)).status_code == 404
        assert (await alice.post(bob_path + "/resume", json={})).status_code == 404
        assert BusinessService(settings.app_data_dir, "alice").list_tickets() == []
        assert len(BusinessService(settings.app_data_dir, "bob").list_tickets()) == 1

        stale = bob.cookies.get("itagent_session")
        assert (await bob.post("/api/session/logout", json={})).is_success
        assert (
            await bob.get("/api/tasks", headers={"Cookie": f"itagent_session={stale}"})
        ).status_code == 401
