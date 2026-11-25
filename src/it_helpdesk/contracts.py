import hashlib
import json
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class TicketProposal(StrictModel):
    title: str = Field(min_length=1, max_length=160)
    category: Literal["vpn", "account", "software"]


class TicketPayload(StrictModel):
    title: str = Field(min_length=1, max_length=160)
    category: Literal["vpn", "account", "software"] = "vpn"
    description: str = Field(min_length=1, max_length=6000)
    device_id: str | None = None
    attempted_steps: list[str] = Field(default_factory=list, max_length=30)
    evidence_ids: list[str] = Field(default_factory=list, max_length=30)
    urgency: Literal["low", "normal", "high"] = "normal"


class OperationState(StrEnum):
    PREPARED = "prepared"
    DISPATCHED = "dispatched"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNKNOWN = "unknown"


class Envelope(StrictModel):
    ok: bool
    data: Any = None
    error_code: str | None = None
    retryable: bool = False
    operation_id: str | None = None


class DomainError(Exception):
    def __init__(self, code: str, retryable: bool = False):
        self.code = code
        self.retryable = retryable
        super().__init__(code)


def canonical(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value: dict) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()
