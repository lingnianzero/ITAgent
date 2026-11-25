import json

import pytest
from typer.testing import CliRunner

from it_helpdesk.cli import app
from it_helpdesk.contracts import TicketPayload
from it_helpdesk.services import BusinessService
from it_helpdesk.storage import TaskStore, connect
from it_helpdesk.task_memory import TaskMemory


def test_service_construction_does_not_create_databases(tmp_path):
    BusinessService(tmp_path, "alice")
    BusinessService(tmp_path, "bob")
    TaskStore(tmp_path)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("old_schema", [1, 2, 3])
def test_init_db_creates_empty_tables_and_preserves_existing_records(tmp_path, monkeypatch, old_schema):
    monkeypatch.setenv("APP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("APP_DEMO_MODE", "true")
    runner = CliRunner()
    result = runner.invoke(app, ["init-db"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["records_inserted"] == 0
    assert "users" not in report
    for name, tables in {
        "business": {"tickets", "ledger", "ticket_events"},
        "application": {"tasks", "actions", "task_turns", "ticket_drafts", "turn_details"},
    }.items():
        with connect(tmp_path / f"{name}.sqlite") as db:
            actual = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert actual == tables
            for table in tables:
                assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    service = BusinessService(tmp_path, "alice")
    ticket = service.create_ticket(TicketPayload(title="VPN", description="E102"), "key", "op")
    store = TaskStore(tmp_path)
    task = store.new_task("alice")
    action = store.prepare(
        task["task_id"], "alice", TicketPayload(title="旧任务", description="E102"), authorized=True
    )
    before_upgrade = store.action(action["operation_id"], "alice")
    memory = TaskMemory(tmp_path, task["task_id"], "alice")
    if old_schema >= 2:
        question = "VPN 客户端 2.0 报错 E102"
        memory.append(
            question,
            {"backend": "live", "answer": "已记录。", "evidence_ids": []},
            memory.recall(question),
            None,
        )
    with connect(store.path) as db:
        db.execute("DROP TABLE turn_details")
        if old_schema < 3:
            db.execute("DROP TABLE ticket_drafts")
        if old_schema == 1:
            db.execute("DROP TABLE task_turns")
        db.execute(f"PRAGMA user_version={old_schema}")
    old_memory = memory.recall() if old_schema >= 2 else None
    for command in ["init-db", "seed-demo"]:
        repeated = runner.invoke(app, [command])
        assert repeated.exit_code == 0, repeated.output
        assert service.list_tickets() == [ticket]
        assert len(service.get_ticket(ticket["ticket_id"])["events"]) == 1
        assert store.action(action["operation_id"], "alice") == before_upgrade
        with connect(store.path) as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == 4
            assert db.execute("SELECT count(*) FROM ticket_drafts").fetchone()[0] == 0
        if old_schema >= 2:
            assert memory.recall() == old_memory
        else:
            assert not memory.recall().recent_turns
