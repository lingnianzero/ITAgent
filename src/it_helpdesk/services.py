import json
from pathlib import Path
from typing import Literal

from it_helpdesk.contracts import DomainError, TicketPayload, canonical, digest
from it_helpdesk.storage import connect, new_id, transaction

DEMO_USERS = {"alice", "bob"}


def validate_user(user: str) -> str:
    if user not in DEMO_USERS:
        raise DomainError("INVALID_DEMO_USER")
    return user


class BusinessService:
    def __init__(self, directory: Path, user: str):
        self.user = validate_user(user)
        self.path = directory / "business.sqlite"
        with connect(self.path) as db:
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

    def devices(self) -> list[dict]:
        return [
            {"device_id": f"{self.user}-laptop", "os": "Windows 11", "vpn_version": "2.0", "is_mock": True}
        ]

    def service_status(self, service_name: str) -> dict:
        if service_name.lower() not in {"vpn", "account", "software"}:
            raise DomainError("UNKNOWN_SERVICE")
        return {
            "service": service_name.lower(),
            "status": "operational",
            "is_mock": True,
            "notice": "合成服务状态，不代表真实企业",
        }

    def _ticket(self, db, ticket_id: str) -> dict:
        row = db.execute(
            "SELECT * FROM tickets WHERE ticket_id=? AND user_id=?", (ticket_id, self.user)
        ).fetchone()
        if row is None:
            raise DomainError("NOT_FOUND_OR_FORBIDDEN")
        value = dict(row)
        value["payload"] = json.loads(value["payload"])
        return value

    def get_ticket(self, ticket_id: str) -> dict:
        with connect(self.path) as db:
            value = self._ticket(db, ticket_id)
            value["events"] = [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM ticket_events WHERE ticket_id=? ORDER BY event_id", (ticket_id,)
                )
            ]
        return value

    def list_tickets(self, status: str | None = None) -> list[dict]:
        with connect(self.path) as db:
            rows = db.execute(
                "SELECT ticket_id FROM tickets WHERE user_id=? AND (? IS NULL OR status=?)",
                (self.user, status, status),
            ).fetchall()
            return [self._ticket(db, row[0]) for row in rows]

    def _write(self, key: str, operation_id: str, payload: dict, effect) -> dict:
        if not key or not operation_id:
            raise DomainError("MISSING_OPERATION_ID")
        hashed = digest(payload)
        with connect(self.path) as db, transaction(db):
            old = db.execute("SELECT * FROM ledger WHERE idempotency_key=?", (key,)).fetchone()
            if old:
                if (
                    old["user_id"] != self.user
                    or old["payload_hash"] != hashed
                    or old["operation_id"] != operation_id
                ):
                    raise DomainError("IDEMPOTENCY_CONFLICT")
                return json.loads(old["result"])
            if db.execute("SELECT 1 FROM ledger WHERE operation_id=?", (operation_id,)).fetchone():
                raise DomainError("IDEMPOTENCY_CONFLICT")
            result = effect(db)
            db.execute(
                "INSERT INTO ledger VALUES(?,?,?,?,?)",
                (key, operation_id, self.user, hashed, canonical(result)),
            )
            return result

    def create_ticket(self, payload: TicketPayload, key: str, operation_id: str) -> dict:
        if payload.device_id and payload.device_id not in {d["device_id"] for d in self.devices()}:
            raise DomainError("DEVICE_NOT_FOUND_OR_FORBIDDEN")

        def effect(db):
            ticket_id = new_id("IT")
            db.execute(
                "INSERT INTO tickets(ticket_id,user_id,payload) VALUES(?,?,?)",
                (ticket_id, self.user, canonical(payload.model_dump())),
            )
            db.execute(
                "INSERT INTO ticket_events(ticket_id,kind,data,version) VALUES(?,?,?,1)",
                (ticket_id, "created", canonical(payload.model_dump())),
            )
            return self._ticket(db, ticket_id)

        return self._write(key, operation_id, {"kind": "create", **payload.model_dump()}, effect)

    def comment(
        self, ticket_id: str, comment: str, expected_version: int, key: str, operation_id: str
    ) -> dict:
        if not comment.strip() or len(comment) > 4000:
            raise DomainError("INVALID_COMMENT")
        return self._change(ticket_id, "comment", {"comment": comment}, expected_version, key, operation_id)

    def transition(
        self,
        ticket_id: str,
        target: Literal["closed", "open"],
        reason: str,
        expected_version: int,
        key: str,
        operation_id: str,
    ) -> dict:
        if target not in {"closed", "open"} or not reason.strip():
            raise DomainError("INVALID_TRANSITION")
        return self._change(
            ticket_id, "transition", {"status": target, "reason": reason}, expected_version, key, operation_id
        )

    def _change(self, ticket_id: str, kind: str, data: dict, version: int, key: str, op: str) -> dict:
        def effect(db):
            old = self._ticket(db, ticket_id)
            if kind == "transition" and old["status"] == data["status"]:
                raise DomainError("INVALID_TRANSITION")
            status = data.get("status", old["status"])
            cursor = db.execute(
                """UPDATE tickets SET status=?, version=version+1
                                  WHERE ticket_id=? AND user_id=? AND version=?""",
                (status, ticket_id, self.user, version),
            )
            if cursor.rowcount != 1:
                raise DomainError("VERSION_CONFLICT")
            db.execute(
                "INSERT INTO ticket_events(ticket_id,kind,data,version) VALUES(?,?,?,?)",
                (ticket_id, kind, canonical(data), version + 1),
            )
            return self._ticket(db, ticket_id)

        return self._write(
            key, op, {"kind": kind, "ticket_id": ticket_id, "version": version, **data}, effect
        )
