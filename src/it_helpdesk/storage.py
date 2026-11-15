import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path

from it_helpdesk.contracts import DomainError, TicketPayload, canonical, digest


@contextmanager
def connect(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=5, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA busy_timeout=5000")
    db.execute("PRAGMA foreign_keys=ON")
    try:
        yield db
    finally:
        db.close()


@contextmanager
def transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def initialize_business_database(directory: Path) -> None:
    """Ensure shared business tables exist, independently of any user."""
    with connect(directory / "business.sqlite") as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS tickets(
            ticket_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, payload TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open', version INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS ledger(
            idempotency_key TEXT PRIMARY KEY, operation_id TEXT NOT NULL UNIQUE,
            user_id TEXT NOT NULL, payload_hash TEXT NOT NULL, result TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS ticket_events(
            event_id INTEGER PRIMARY KEY, ticket_id TEXT NOT NULL REFERENCES tickets(ticket_id),
            kind TEXT NOT NULL, data TEXT NOT NULL, version INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        PRAGMA user_version=1;
        """)


def initialize_application_database(directory: Path) -> None:
    """Ensure task and action tables exist without inserting records."""
    with connect(directory / "application.sqlite") as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS tasks(
            task_id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
            thread_id TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS actions(
            operation_id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(task_id),
            slot TEXT NOT NULL, idempotency_key TEXT NOT NULL UNIQUE,
            payload TEXT NOT NULL, payload_hash TEXT NOT NULL, authorized_hash TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('prepared','dispatched','succeeded','failed','unknown')),
            result TEXT, UNIQUE(task_id, slot));
        PRAGMA user_version=1;
        """)


def initialize_databases(directory: Path) -> None:
    initialize_business_database(directory)
    initialize_application_database(directory)


class TaskStore:
    """Application intents. The business ledger lives in a separate database."""

    def __init__(self, directory: Path):
        self.path = directory / "application.sqlite"

    def new_task(self, user: str) -> dict:
        task = {"task_id": new_id("task"), "user_id": user, "thread_id": new_id("thread")}
        with connect(self.path) as db:
            db.execute(
                "INSERT INTO tasks(task_id,user_id,thread_id) VALUES(:task_id,:user_id,:thread_id)", task
            )
        return task

    def get_task(self, task_id: str, user: str) -> dict:
        with connect(self.path) as db:
            row = db.execute("SELECT * FROM tasks WHERE task_id=? AND user_id=?", (task_id, user)).fetchone()
        if row is None:
            raise DomainError("NOT_FOUND_OR_FORBIDDEN")
        return dict(row)

    def list_tasks(self, user: str) -> list[dict]:
        with connect(self.path) as db:
            return [
                dict(r)
                for r in db.execute("SELECT * FROM tasks WHERE user_id=? ORDER BY created_at", (user,))
            ]

    def prepare(
        self,
        task_id: str,
        user: str,
        payload: TicketPayload,
        *,
        authorized: bool,
        slot: str = "create_ticket",
    ) -> dict:
        self.get_task(task_id, user)
        if not authorized:
            raise DomainError("AUTHORIZATION_REQUIRED")
        value = payload.model_dump()
        hashed = digest(value)
        with connect(self.path) as db, transaction(db):
            old = db.execute("SELECT * FROM actions WHERE task_id=? AND slot=?", (task_id, slot)).fetchone()
            if old:
                if old["payload_hash"] != hashed:
                    raise DomainError("PAYLOAD_CONFLICT")
                return dict(old)
            op = {
                "operation_id": new_id("op"),
                "task_id": task_id,
                "slot": slot,
                "idempotency_key": new_id("key"),
                "payload": canonical(value),
                "payload_hash": hashed,
                "authorized_hash": hashed,
                "state": "prepared",
            }
            db.execute(
                """INSERT INTO actions(operation_id,task_id,slot,idempotency_key,payload,
                       payload_hash,authorized_hash,state) VALUES(:operation_id,:task_id,:slot,
                       :idempotency_key,:payload,:payload_hash,:authorized_hash,:state)""",
                op,
            )
            return op

    def action(self, operation_id: str, user: str) -> dict:
        with connect(self.path) as db:
            row = db.execute(
                """SELECT a.* FROM actions a JOIN tasks t USING(task_id)
                             WHERE a.operation_id=? AND t.user_id=?""",
                (operation_id, user),
            ).fetchone()
        if row is None:
            raise DomainError("NOT_FOUND_OR_FORBIDDEN")
        return dict(row)

    def task_action(self, task_id: str, user: str) -> dict:
        self.get_task(task_id, user)
        with connect(self.path) as db:
            row = db.execute(
                "SELECT * FROM actions WHERE task_id=? AND slot='create_ticket'", (task_id,)
            ).fetchone()
        if row is None:
            raise DomainError("NO_PREPARED_ACTION")
        return dict(row)

    def update_action(self, operation_id: str, user: str, state: str, result: dict | None = None) -> None:
        self.action(operation_id, user)
        with connect(self.path) as db:
            db.execute(
                "UPDATE actions SET state=?, result=? WHERE operation_id=?",
                (state, canonical(result) if result is not None else None, operation_id),
            )
