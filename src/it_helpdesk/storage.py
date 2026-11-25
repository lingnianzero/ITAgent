import fcntl
import json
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


@contextmanager
def task_lock(directory: Path, task_id: str):
    """Cross-process local task ownership, released by the OS even after a process kill."""
    locks = directory / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    with (locks / f"{task_id}.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise DomainError("TASK_BUSY", retryable=True) from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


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
    """Ensure application tables exist; upgrading existing databases preserves their rows."""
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
        CREATE TABLE IF NOT EXISTS task_turns(
            turn_id INTEGER PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(task_id),
            context_revision INTEGER NOT NULL, question TEXT NOT NULL,
            backend TEXT NOT NULL, answer TEXT NOT NULL, evidence_ids TEXT NOT NULL,
            user_facts TEXT NOT NULL, reported_attempt TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE INDEX IF NOT EXISTS task_turns_by_context
            ON task_turns(task_id, context_revision, turn_id);
        CREATE INDEX IF NOT EXISTS task_turns_by_task ON task_turns(task_id, turn_id);
        CREATE TABLE IF NOT EXISTS ticket_drafts(
            draft_id TEXT PRIMARY KEY, task_id TEXT NOT NULL UNIQUE REFERENCES tasks(task_id),
            turn_id INTEGER NOT NULL REFERENCES task_turns(turn_id), payload TEXT NOT NULL,
            operation_id TEXT REFERENCES actions(operation_id));
        CREATE TABLE IF NOT EXISTS turn_details(
            turn_id INTEGER PRIMARY KEY REFERENCES task_turns(turn_id), details TEXT NOT NULL);
        PRAGMA user_version=4;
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

    def list_tasks(self, user: str, *, summaries=False) -> list[dict]:
        fields = "t.*"
        if summaries:
            fields += """, (SELECT substr(question,1,65) FROM task_turns WHERE task_id=t.task_id
                          ORDER BY turn_id LIMIT 1) AS title"""
        with connect(self.path) as db:
            order = "created_at DESC, rowid DESC" if summaries else "created_at, rowid"
            return [
                dict(row)
                for row in db.execute(
                    f"SELECT {fields} FROM tasks t WHERE user_id=? ORDER BY {order}",
                    (user,),
                )
            ]

    def ticket_status(self, task_id: str, user: str) -> dict | None:
        try:
            row = self.task_action(task_id, user)
        except DomainError as exc:
            if exc.code == "NO_PREPARED_ACTION":
                return None
            raise
        result = json.loads(row["result"]) if row["result"] else None
        return {"state": row["state"], "result": result}

    def recent_questions(self, user: str) -> list[dict]:
        with connect(self.path) as db:
            return [
                dict(row)
                for row in db.execute(
                    """SELECT turns.task_id, turns.question, turns.created_at
                       FROM task_turns turns JOIN tasks ON tasks.task_id=turns.task_id
                       WHERE tasks.user_id=? ORDER BY turns.turn_id DESC LIMIT 50""",
                    (user,),
                )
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
        with connect(self.path) as db, transaction(db):
            return self._prepare_action(db, task_id, payload, slot)

    @staticmethod
    def _prepare_action(db, task_id: str, payload: TicketPayload, slot: str) -> dict:
        value = payload.model_dump()
        hashed = digest(value)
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

    @staticmethod
    def has_ticket_action(db, task_id: str) -> bool:
        return (
            db.execute(
                "SELECT 1 FROM actions WHERE task_id=? AND slot='create_ticket'", (task_id,)
            ).fetchone()
            is not None
        )

    @staticmethod
    def save_ticket_draft(db, task_id: str, turn_id: int, payload: TicketPayload) -> dict:
        draft_id = new_id("draft")
        value = payload.model_dump()
        db.execute(
            """INSERT INTO ticket_drafts(draft_id, task_id, turn_id, payload) VALUES(?, ?, ?, ?)
            ON CONFLICT(task_id) DO UPDATE SET
                draft_id=excluded.draft_id, turn_id=excluded.turn_id, payload=excluded.payload""",
            (draft_id, task_id, turn_id, canonical(value)),
        )
        return {"draft_id": draft_id, "turn_id": turn_id, "status": "awaiting_confirmation", "payload": value}

    @staticmethod
    def _ticket_draft(db, task_id: str):
        return db.execute(
            """SELECT d.*, a.state AS write_state,
                      d.turn_id = (SELECT max(turn_id) FROM task_turns WHERE task_id=d.task_id) AS is_current
               FROM ticket_drafts d LEFT JOIN actions a ON a.operation_id=d.operation_id WHERE d.task_id=?""",
            (task_id,),
        ).fetchone()

    def ticket_draft(self, task_id: str, user: str) -> dict | None:
        self.get_task(task_id, user)
        with connect(self.path) as db:
            row = self._ticket_draft(db, task_id)
        if row is None:
            return None
        draft = {
            "draft_id": row["draft_id"],
            "turn_id": row["turn_id"],
            "status": "confirmed"
            if row["operation_id"]
            else ("awaiting_confirmation" if row["is_current"] else "superseded"),
            "payload": TicketPayload.model_validate_json(row["payload"]).model_dump(),
        }
        if row["operation_id"]:
            draft.update(operation_id=row["operation_id"], write_state=row["write_state"])
        return draft

    def confirm_ticket_draft(self, task_id: str, user: str, draft_id: str) -> str:
        self.get_task(task_id, user)
        with connect(self.path) as db, transaction(db):
            draft = self._ticket_draft(db, task_id)
            if draft is None or draft["draft_id"] != draft_id:
                raise DomainError("TICKET_DRAFT_NOT_FOUND")
            if draft["operation_id"]:
                return draft["operation_id"]
            if not draft["is_current"]:
                raise DomainError("TICKET_DRAFT_SUPERSEDED")
            if self.has_ticket_action(db, task_id):
                raise DomainError("TICKET_ACTION_ALREADY_PREPARED")
            payload = TicketPayload.model_validate_json(draft["payload"])
            op = self._prepare_action(db, task_id, payload, "create_ticket")
            db.execute(
                "UPDATE ticket_drafts SET operation_id=? WHERE draft_id=?", (op["operation_id"], draft_id)
            )
            return op["operation_id"]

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
