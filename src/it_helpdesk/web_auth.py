"""Opt-in local demo authentication with persistent accounts and process-local sessions."""

import hmac
import secrets
from time import monotonic

from pydantic import Field, SecretStr

from it_helpdesk.accounts import ADMIN, USERNAME_PATTERN, Accounts, password_hash
from it_helpdesk.contracts import DomainError, StrictModel

COOKIE = "itagent_session"
SESSION_SECONDS = 8 * 60 * 60


class Login(StrictModel):
    user: str = Field(pattern=USERNAME_PATTERN, max_length=32)
    password: SecretStr = Field(min_length=1, max_length=256)


class AccountCreation(Login):
    password: SecretStr = Field(min_length=12, max_length=256)


class DemoSessions:
    def __init__(self, accounts: Accounts, *, admin: str, alice: str, bob: str):
        passwords = {user: value for user, value in ((ADMIN, admin), ("alice", alice), ("bob", bob)) if value}
        if any(not 12 <= len(password) <= 256 for password in passwords.values()) or (
            len(set(passwords.values())) != len(passwords)
        ):
            raise ValueError("Configure distinct demo passwords of 12–256 characters")
        if not admin and bool(alice) != bool(bob):
            raise ValueError("Configure both legacy demo passwords or set the demo admin password")
        self.accounts = accounts
        self.sessions: dict[str, tuple[str, float, int]] = {}
        accounts.initialize()
        for user, password in passwords.items():
            if accounts.get(user) is None:
                accounts.create(user, password, seed=True)
        self.dummy_salt = secrets.token_bytes(16)

    @property
    def enabled(self) -> bool:
        return self.accounts.configured()

    def verify(self, login: Login) -> int:
        if not self.enabled:
            raise DomainError("LOGIN_DISABLED")
        row = self.accounts.get(login.user)
        actual = password_hash(login.password.get_secret_value(), row["salt"] if row else self.dummy_salt)
        if row is None or not hmac.compare_digest(actual, row["password_hash"]) or not row["active"]:
            raise DomainError("INVALID_CREDENTIALS")
        return row["session_version"]

    def start(self, user: str, version: int, previous: str | None) -> str:
        self.end(previous)
        now = monotonic()
        self.sessions = {token: session for token, session in self.sessions.items() if session[1] > now}
        token = secrets.token_urlsafe(32)
        self.sessions[token] = (user, now + SESSION_SECONDS, version)
        return token

    def end(self, token: str | None) -> None:
        if token:
            self.sessions.pop(token, None)

    def user(self, token: str | None) -> str | None:
        if not self.enabled:
            return "alice"
        session = self.sessions.get(token) if token else None
        if session and session[1] > monotonic():
            row = self.accounts.get(session[0])
            if row is not None and row["active"] and row["session_version"] == session[2]:
                return session[0]
        self.end(token)
        return None
