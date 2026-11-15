import asyncio
import json
import os
import sys

import pytest

from it_helpdesk.contracts import TicketPayload
from it_helpdesk.mcp_client import MCPTools
from it_helpdesk.retrieval import build_index
from it_helpdesk.services import BusinessService
from it_helpdesk.workflow import Application


async def test_real_mcp_discovery_read_and_bound_identity(settings):
    build_index(settings)
    async with MCPTools(settings, "bob") as tools:
        assert {"search_knowledge", "create_ticket", "get_my_devices"} <= tools.schemas.keys()
        for _, schema, _ in tools.schemas.values():
            assert "user_id" not in schema.get("properties", {})
        assert "create_ticket" not in [t["function"]["name"] for t in tools.model_tools()]
        devices = await tools.call("get_my_devices", {})
        assert devices["ok"] and devices["data"][0]["device_id"] == "bob-laptop"
        search = await tools.call("search_knowledge", {"query": "E102"})
        assert search["ok"] and search["data"]["evidence"]
        fake_op = await tools.call("create_ticket", {"operation_id": "nonexistent"})
        assert not fake_op["ok"]


async def test_authorized_workflow_resume_and_replay(settings):
    application = Application(settings, "alice")
    task = application.prepare_ticket(TicketPayload(title="VPN", description="E102"), True)
    first = await application.run(task["task_id"])
    second = await Application(settings, "alice").run(task["task_id"], replay=True)
    assert first["result"]["ok"]
    assert first["result"]["data"]["ticket_id"] == second["result"]["data"]["ticket_id"]
    assert len(BusinessService(settings.app_data_dir, "alice").list_tickets()) == 1


@pytest.mark.parametrize("fault", ["after-prepare", "after-commit", "after-result"])
async def test_process_death_and_restart_reconciles_business_ledger(settings, fault):
    env = {**os.environ, "APP_DATA_DIR": str(settings.app_data_dir), "APP_DEMO_MODE": "true"}
    # Own application process, real MCP server processes and actual on-disk databases.
    command = [
        sys.executable,
        "-m",
        "it_helpdesk.cli",
        "ticket-create",
        "VPN",
        "E102",
        "--authorize",
        "--fault",
        fault,
    ]
    process = await asyncio.create_subprocess_exec(
        *command, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    stdout, stderr = await asyncio.wait_for(process.communicate(), 60)
    assert process.returncode != 0, (stdout, stderr)
    app = Application(settings, "alice")
    tasks = app.store.list_tasks("alice")
    assert len(tasks) == 1
    task_id = tasks[0]["task_id"]
    before = app.store.task_action(task_id, "alice")
    if fault == "after-prepare":
        assert before["state"] == "prepared"
        assert BusinessService(settings.app_data_dir, "alice").list_tickets() == []
    if fault == "after-commit":
        assert before["state"] == "unknown"
        assert len(BusinessService(settings.app_data_dir, "alice").list_tickets()) == 1
    # Restart a completely separate executor, not just reinstantiate Python objects.
    restarted = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "it_helpdesk.cli",
        "resume",
        task_id,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(restarted.communicate(), 60)
    assert restarted.returncode == 0, (out, err)
    response = json.loads(out)
    assert response["result"]["ok"]
    action = app.store.task_action(task_id, "alice")
    assert action["operation_id"] == before["operation_id"]
    assert action["idempotency_key"] == before["idempotency_key"]
    assert action["state"] == "succeeded"
    tickets = BusinessService(settings.app_data_dir, "alice").list_tickets()
    assert len(tickets) == 1
    assert tickets[0]["ticket_id"] == response["result"]["data"]["ticket_id"]


async def test_cross_user_mcp_cannot_execute_authorized_action(settings):
    app = Application(settings, "alice")
    task = app.prepare_ticket(TicketPayload(title="VPN", description="E102"), True)
    async with MCPTools(settings, "bob", knowledge=False) as tools:
        result = await tools.call("create_ticket", {"operation_id": task["operation_id"]})
        assert not result["ok"] and result["error_code"] == "NOT_FOUND_OR_FORBIDDEN"
    assert BusinessService(settings.app_data_dir, "alice").list_tickets() == []


async def test_payload_tampering_cannot_reuse_authorization(settings):
    from it_helpdesk.storage import connect

    app = Application(settings, "alice")
    task = app.prepare_ticket(TicketPayload(title="VPN", description="E102"), True)
    with connect(app.store.path) as db:
        db.execute(
            "UPDATE actions SET payload=? WHERE operation_id=?",
            (
                TicketPayload(title="tampered", description="different").model_dump_json(),
                task["operation_id"],
            ),
        )
    async with MCPTools(settings, "alice", knowledge=False) as tools:
        result = await tools.call("create_ticket", {"operation_id": task["operation_id"]})
    assert not result["ok"] and result["error_code"] == "AUTHORIZATION_REQUIRED"
    assert BusinessService(settings.app_data_dir, "alice").list_tickets() == []


async def test_trace_does_not_save_ticket_content(settings):
    app = Application(settings, "alice")
    task = app.prepare_ticket(
        TicketPayload(title="private-title", description="private-password-marker"), True
    )
    await app.run(task["task_id"])
    trace = (settings.app_data_dir / "traces.jsonl").read_text()
    assert "private-title" not in trace and "private-password-marker" not in trace
    events = [json.loads(line) for line in trace.splitlines()]
    assert any(e["event"] == "write_result" and e["ok"] for e in events)
    assert all(e["task_id"] == task["task_id"] for e in events)
