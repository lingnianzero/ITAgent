from concurrent.futures import ThreadPoolExecutor

import pytest

from it_helpdesk.contracts import DomainError, TicketPayload
from it_helpdesk.services import BusinessService
from it_helpdesk.storage import TaskStore, connect
from it_helpdesk.workflow import Application, task_lock


def payload(**kwargs):
    return TicketPayload(title="VPN E102", description="Windows 11 / 2.0", **kwargs)


def test_unauthorized_preparation_creates_nothing(settings):
    application = Application(settings, "alice")
    with pytest.raises(DomainError, match="AUTHORIZATION_REQUIRED"):
        application.prepare_ticket(payload(), False)
    assert application.store.list_tasks("alice") == []


def test_prepared_action_survives_new_store_and_is_payload_bound(settings):
    application = Application(settings, "alice")
    task = application.prepare_ticket(payload(), True)
    store = TaskStore(settings.app_data_dir)
    original = store.action(task["operation_id"], "alice")
    repeated = store.prepare(task["task_id"], "alice", payload(), authorized=True)
    assert original["idempotency_key"] == repeated["idempotency_key"]
    with pytest.raises(DomainError, match="PAYLOAD_CONFLICT"):
        store.prepare(
            task["task_id"], "alice", TicketPayload(title="different", description="new"), authorized=True
        )
    with pytest.raises(DomainError, match="NOT_FOUND_OR_FORBIDDEN"):
        store.action(task["operation_id"], "bob")


def test_concurrent_duplicate_create_exactly_one_ledger_and_ticket(settings):
    business = BusinessService(settings.app_data_dir, "alice")
    with ThreadPoolExecutor(max_workers=5) as executor:
        results = list(
            executor.map(lambda _: business.create_ticket(payload(), "same-key", "same-op"), range(12))
        )
    assert len({r["ticket_id"] for r in results}) == 1
    assert len(business.list_tickets()) == 1
    with connect(business.path) as db:
        assert db.execute("SELECT count(*) FROM ledger").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM ticket_events").fetchone()[0] == 1
    with pytest.raises(DomainError, match="IDEMPOTENCY_CONFLICT"):
        business.create_ticket(TicketPayload(title="other", description="different"), "same-key", "same-op")


def test_operation_id_cannot_be_rebound_to_new_key(settings):
    business = BusinessService(settings.app_data_dir, "alice")
    business.create_ticket(payload(), "key1", "operation1")
    with pytest.raises(DomainError, match="IDEMPOTENCY_CONFLICT"):
        business.create_ticket(payload(), "key2", "operation1")


def test_transaction_rolls_back_ticket_when_ledger_fails(settings):
    business = BusinessService(settings.app_data_dir, "alice")
    with connect(business.path) as db:
        db.execute("""CREATE TRIGGER reject_ledger BEFORE INSERT ON ledger
                      BEGIN SELECT RAISE(ABORT, 'injected'); END""")
    with pytest.raises(Exception, match="injected"):
        business.create_ticket(payload(), "key", "op")
    assert business.list_tickets() == []
    with connect(business.path) as db:
        assert db.execute("SELECT count(*) FROM ticket_events").fetchone()[0] == 0


def test_user_and_device_isolation(settings):
    alice = BusinessService(settings.app_data_dir, "alice")
    bob = BusinessService(settings.app_data_dir, "bob")
    ticket = alice.create_ticket(payload(), "key", "op")
    assert bob.list_tickets() == []
    with pytest.raises(DomainError, match="NOT_FOUND_OR_FORBIDDEN"):
        bob.get_ticket(ticket["ticket_id"])
    with pytest.raises(DomainError, match="DEVICE_NOT_FOUND_OR_FORBIDDEN"):
        alice.create_ticket(payload(device_id="bob-laptop"), "k2", "o2")


def test_two_writers_same_expected_version_only_one_wins(settings):
    business = BusinessService(settings.app_data_dir, "alice")
    ticket = business.create_ticket(payload(), "key", "op")

    def update(i):
        try:
            return business.comment(ticket["ticket_id"], f"comment {i}", 1, f"k{i}", f"op{i}")
        except DomainError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(update, [1, 2]))
    assert sum(isinstance(r, dict) for r in results) == 1
    assert "VERSION_CONFLICT" in results
    latest = business.get_ticket(ticket["ticket_id"])
    assert latest["version"] == 2
    assert len(latest["events"]) == 2


def test_transition_and_comment_retries_do_not_repeat_events(settings):
    business = BusinessService(settings.app_data_dir, "alice")
    ticket = business.create_ticket(payload(), "key", "op")
    first = business.transition(ticket["ticket_id"], "closed", "用户明确关闭", 1, "close", "close-op")
    again = business.transition(ticket["ticket_id"], "closed", "用户明确关闭", 1, "close", "close-op")
    assert first == again
    assert len(business.get_ticket(ticket["ticket_id"])["events"]) == 2


def test_same_task_conflict_and_independent_task_lock(settings):
    settings.initialize()
    with task_lock(settings.app_data_dir, "task_one"):
        with pytest.raises(DomainError, match="TASK_BUSY"), task_lock(settings.app_data_dir, "task_one"):
            pass
        with task_lock(settings.app_data_dir, "task_two"):
            pass
