import httpx
from pydantic import SecretStr
from pytest import raises

from it_helpdesk.accounts import Accounts
from it_helpdesk.contracts import DomainError
from it_helpdesk.mcp_client import MCPTools
from it_helpdesk.storage import TaskStore
from it_helpdesk.task_memory import TaskMemory
from it_helpdesk.web import create_app

ADMIN_PASSWORD = "admin-local-test-password"
MEMBER_PASSWORD = "member-local-test-password"


def browser(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost")


async def sign_in(client, user, password):
    return await client.post("/api/session/login", json={"user": user, "password": password})


async def test_admin_can_switch_account_status_across_web_instances(settings):
    settings.demo_admin_password = SecretStr(ADMIN_PASSWORD)
    app = create_app(settings)
    account = {"user": "demo_member", "password": MEMBER_PASSWORD}
    async with browser(app) as admin, browser(app) as member:
        assert (await admin.get("/api/admin/accounts")).status_code == 401
        assert (await sign_in(admin, "admin", ADMIN_PASSWORD)).is_success
        assert (await admin.get("/api/tasks")).status_code == 403
        response = await admin.post("/api/admin/accounts", json=account)
        assert response.status_code == 201
        assert (await admin.post("/api/admin/accounts", json=account)).status_code == 409
        row = Accounts(settings.app_data_dir).get(account["user"])
        assert row["password_hash"] != MEMBER_PASSWORD.encode()

        assert (await sign_in(member, **account)).is_success
        assert (await member.post("/api/admin/accounts", json=account)).status_code == 403
        status_path = "/api/admin/accounts/status"
        member_off = {"user": account["user"], "active": False}
        member_on = {"user": account["user"], "active": True}
        assert (await member.post(status_path, json=member_off)).status_code == 403
        assert (await admin.post(status_path, json={"user": "admin", "active": False})).status_code == 409
        assert (await admin.post(status_path, json={"user": "admin", "active": True})).status_code == 409
        assert (
            await member.post("/api/admin/accounts/deactivate", json={"user": "admin"})
        ).status_code == 403
        assert (await admin.post("/api/admin/accounts/deactivate", json={"user": "admin"})).status_code == 409
        task = (await member.post("/api/tasks", json={})).json()
        path = "/api/tasks/" + task["task_id"]
        assert (await member.get(path)).is_success
        memory = TaskMemory(settings.app_data_dir, task["task_id"], account["user"])
        question = "如何申请软件许可证？"
        memory.append(
            question,
            {"backend": "fake", "answer": "测试答复", "evidence_ids": []},
            memory.recall(question),
            None,
        )
        other_task = TaskStore(settings.app_data_dir).new_task("alice")
        other = TaskMemory(settings.app_data_dir, other_task["task_id"], "alice")
        other.append(
            "另一用户的提问",
            {"backend": "fake", "answer": "测试答复", "evidence_ids": []},
            other.recall(),
            None,
        )
        detail_path = "/api/admin/accounts/" + account["user"]
        assert (await member.get(detail_path)).status_code == 403
        assert (await admin.get("/api/admin/accounts/unknown")).status_code == 404
        details = (await admin.get(detail_path)).json()
        assert set(details) == {"user", "active", "admin", "questions"}
        assert [item["question"] for item in details["questions"]] == [question]
        assert set(details["questions"][0]) == {"task_id", "question", "created_at"}
        async with MCPTools(settings, account["user"], knowledge=False) as tools:
            devices = await tools.call("get_my_devices", {})
            assert devices["data"][0]["device_id"] == "demo_member-laptop"

        # Clearing bootstrap credentials and starting a new process retains both accounts.
        settings.demo_admin_password = SecretStr("")
        second = create_app(settings)
        async with browser(second) as admin2, browser(second) as member2:
            assert (await sign_in(admin2, "admin", ADMIN_PASSWORD)).is_success
            assert (await sign_in(member2, **account)).is_success
            assert (await member2.get(path)).is_success
            assert (await admin2.post(status_path, json=member_off)).json() == member_off
            assert (await member2.get(path)).status_code == 401
            inactive_details = (await admin2.get(detail_path)).json()
            assert not inactive_details["active"] and inactive_details["questions"] == details["questions"]
            assert (await sign_in(member2, **account)).status_code == 401
            assert (await admin.post("/api/admin/accounts", json=account)).status_code == 409
            listed = (await admin.get("/api/admin/accounts")).json()["accounts"]
            assert {"user": account["user"], "active": False, "admin": False} in listed
            with raises(DomainError, match="ACCOUNT_INACTIVE"):
                MCPTools(settings, account["user"], knowledge=False)
            assert (await admin2.post(status_path, json=member_on)).json() == member_on

        # This client made no requests during the disabled period.
        assert (await member.get(path)).status_code == 401
        assert (await sign_in(member, **account)).is_success
        assert (await admin.post(status_path, json=member_on)).json() == member_on
        assert (await member.get(path)).is_success

    stored = TaskStore(settings.app_data_dir).get_task(task["task_id"], "demo_member")
    assert all(stored[key] == value for key, value in task.items())


async def test_enabling_admin_ends_legacy_anonymous_web_access(settings):
    anonymous = create_app(settings)
    async with browser(anonymous) as client:
        assert (await client.get("/api/tasks")).is_success
        assert (
            await client.post("/api/admin/accounts/deactivate", json={"user": "alice"})
        ).status_code == 403
        settings.demo_admin_password = SecretStr(ADMIN_PASSWORD)
        create_app(settings)
        assert (await client.get("/api/tasks")).status_code == 401
