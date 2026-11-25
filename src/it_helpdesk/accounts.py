"""Persistent identities for the local demo. Business data retains its existing owner IDs."""

import hashlib
import re
import secrets
import sqlite3
from pathlib import Path

from it_helpdesk.contracts import DomainError
from it_helpdesk.storage import connect, transaction

USERNAME_PATTERN = r"^[a-z][a-z0-9_-]{1,31}$"
LEGACY_USERS = frozenset({"alice", "bob"})
ADMIN = "admin"


def password_hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)


class Accounts:
    def __init__(self, directory: Path):
        self.path = directory / "accounts.sqlite"

    def initialize(self) -> None:
        with connect(self.path) as db, transaction(db):
            db.execute("""
                CREATE TABLE IF NOT EXISTS accounts(
                    user_id TEXT PRIMARY KEY,
                    salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0, 1)),
                    session_version INTEGER NOT NULL DEFAULT 0
                )
            """)
            if "session_version" not in {
                column["name"] for column in db.execute("PRAGMA table_info(accounts)")
            }:
                db.execute("ALTER TABLE accounts ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0")

    def get(self, user: str):
        if not self.path.is_file():
            return None
        with connect(self.path) as db:
            return db.execute("SELECT * FROM accounts WHERE user_id=?", (user,)).fetchone()

    def configured(self) -> bool:
        with connect(self.path) as db:
            return db.execute("SELECT 1 FROM accounts LIMIT 1").fetchone() is not None

    def list(self) -> list[dict]:
        with connect(self.path) as db:
            return [
                {"user": row["user_id"], "active": bool(row["active"]), "admin": row["user_id"] == ADMIN}
                for row in db.execute("SELECT user_id, active FROM accounts ORDER BY user_id")
            ]

    def create(self, user: str, password: str, *, seed: bool = False) -> None:
        if not re.fullmatch(USERNAME_PATTERN, user):
            raise DomainError("INVALID_DEMO_USER")
        if user == ADMIN and not seed:
            raise DomainError("RESERVED_ACCOUNT")
        salt = secrets.token_bytes(16)
        digest = password_hash(password, salt)
        sql = """
            INSERT INTO accounts(user_id, salt, password_hash) VALUES(?, ?, ?)
        """
        if seed:
            sql += " ON CONFLICT(user_id) DO NOTHING"
        try:
            with connect(self.path) as db:
                db.execute(sql, (user, salt, digest))
        except sqlite3.IntegrityError as exc:
            raise DomainError("ACCOUNT_EXISTS") from exc

    def set_active(self, user: str, active: bool) -> None:
        if user == ADMIN:
            raise DomainError("RESERVED_ACCOUNT")
        with connect(self.path) as db:
            updated = db.execute(
                "UPDATE accounts SET active=?, session_version=session_version+(active<>?) WHERE user_id=?",
                (active, active, user),
            )
            if not updated.rowcount:
                raise DomainError("ACCOUNT_NOT_FOUND")


def validate_user(user: str, directory: Path) -> str:
    """Validate an owner identity at trusted app, CLI and MCP boundaries."""
    if user == ADMIN or not re.fullmatch(USERNAME_PATTERN, user):
        raise DomainError("INVALID_DEMO_USER")
    account = Accounts(directory).get(user)
    if account is None and user not in LEGACY_USERS:
        raise DomainError("INVALID_DEMO_USER")
    if account is not None and not account["active"]:
        raise DomainError("ACCOUNT_INACTIVE")
    return user
