import json

from typer.testing import CliRunner

from it_helpdesk.cli import app
from it_helpdesk.contracts import TicketPayload
from it_helpdesk.services import BusinessService
from it_helpdesk.storage import TaskStore, connect


def test_service_construction_does_not_create_databases(tmp_path):
    BusinessService(tmp_path, "alice")
    BusinessService(tmp_path, "bob")
    TaskStore(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_init_db_creates_empty_tables_and_preserves_existing_records(tmp_path, monkeypatch):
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
        "application": {"tasks", "actions"},
    }.items():
        with connect(tmp_path / f"{name}.sqlite") as db:
            actual = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert actual == tables
            for table in tables:
                assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    service = BusinessService(tmp_path, "alice")
    ticket = service.create_ticket(TicketPayload(title="VPN", description="E102"), "key", "op")
    for command in ["init-db", "seed-demo"]:
        repeated = runner.invoke(app, [command])
        assert repeated.exit_code == 0, repeated.output
        assert service.list_tickets() == [ticket]
        assert len(service.get_ticket(ticket["ticket_id"])["events"]) == 1
