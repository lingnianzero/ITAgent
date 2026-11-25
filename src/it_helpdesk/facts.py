"""Conservative typed fact provenance for this ask, independent of model assertions."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from it_helpdesk.contracts import DomainError

FIELDS = ("device_id", "error_code", "os", "client_version", "product", "attempted_step")
VERSION_LABEL = r"(?:VPN\s*)?客户端(?:版本|关于页面)?\s*"
VERSION = r"(\d+(?:\.\d+)+)"
VERSION_CHOICES = re.compile(
    VERSION_LABEL
    + r"(?:可能|不确定)?\s*(?:是|为|[:：=])?\s*"
    + VERSION
    + r"\s*(?:或(?:者)?|还是|/)[ \t]*"
    + VERSION,
    re.I,
)


class FactValue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: Literal["device_id", "error_code", "os", "client_version", "product", "attempted_step"]
    value: str | None = Field(default=None, min_length=1, max_length=500)
    status: Literal["user_confirmed", "tool_observed", "knowledge_assertion", "unknown", "conflicting"]
    source: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def provenance(self):
        if self.status in {"unknown", "conflicting"}:
            if self.value is not None:
                raise ValueError("Unknown/conflicting facts must not contain a resolved value")
        elif not self.value or not self.source:
            raise ValueError("Known facts require value and source")
        return self


def user_facts(question):
    """Only explicitly labelled device IDs; ambiguous adjacency never establishes identity.

    This is a narrow demo-language parser, not general multilingual fact extraction.
    """
    values = {field: set() for field in FIELDS}
    patterns = {
        "device_id": r'(?:设备(?:编号|标识|ID)|device_id)\s*(?:是|为|[:：=])\s*[`"“]?([A-Za-z0-9_-]+)',
        "error_code": r'(?:报错|错误码|提示|报)\s*(?:是|为|[:：=])?\s*[`"“]?([EA]\d+)\b',
        "os": r"\b(Windows\s+\d+|macOS|Linux)\b",
        "client_version": VERSION_LABEL + r"(?:是|为|[:：=])?\s*" + VERSION,
    }
    for field, pattern in patterns.items():
        values[field].update(re.findall(pattern, question, re.I))
    for match in VERSION_CHOICES.finditer(question):
        values["client_version"].update(match.groups())
    # New-device E102 is plausibly an error but is deliberately unconfirmed if unlabelled.
    return values


class FactLedger:
    def __init__(self, question, *, user_values: dict[str, list[str]] | None = None):
        self.question = question
        self.user = (
            user_facts(question)
            if user_values is None
            else {field: set(user_values.get(field, ())) for field in FIELDS}
        )
        self.observations = {}

    def observe(self, name, result):
        if not result.get("ok"):
            return
        if name == "get_my_devices" and isinstance(result.get("data"), list):
            for device in result["data"]:
                for field, key in [
                    ("device_id", "device_id"),
                    ("os", "os"),
                    ("client_version", "vpn_version"),
                ]:
                    if isinstance(device.get(key), str):
                        self.observations.setdefault(field, set()).add(device[key])

    def state(self):
        rows = []
        for field in FIELDS:
            user = self.user[field]
            observed = self.observations.get(field, set())
            all_values = user | observed
            conflict = len(all_values) > 1
            rows.append(
                {
                    "field": field,
                    "value": next(iter(all_values)) if len(all_values) == 1 else None,
                    "status": "conflicting"
                    if conflict
                    else "user_confirmed"
                    if user
                    else "tool_observed"
                    if observed
                    else "unknown",
                    "source": "user_message" if user else "get_my_devices" if observed else None,
                    "user_values": sorted(user),
                    "observed_values": sorted(observed),
                }
            )
        return rows

    def validate(self, facts, answer_text="", actions=()):
        declared = set()
        for fact in facts:
            if fact.field in declared:
                raise DomainError("FACT_DUPLICATE_FIELD")
            declared.add(fact.field)
            if fact.status in {"unknown", "conflicting"}:
                continue
            field, value = fact.field, fact.value
            if fact.status == "user_confirmed":
                if field in {"device_id", "error_code", "os", "client_version"}:
                    if value not in self.user[field] or fact.source != "user_message":
                        raise DomainError("FACT_SOURCE_NOT_CONFIRMED")
                elif fact.source != "user_message" or value not in self.question:
                    raise DomainError("FACT_SOURCE_NOT_CONFIRMED")
            elif fact.status == "tool_observed":
                if fact.source != "get_my_devices" or value not in self.observations.get(field, set()):
                    raise DomainError("FACT_SOURCE_NOT_OBSERVED")
            else:
                # Handbooks establish rules, not the current user's concrete device/environment.
                raise DomainError("FACT_KNOWLEDGE_NOT_USER_FACT")
            if len(self.user[field] | self.observations.get(field, set())) > 1:
                raise DomainError("FACT_CONFLICT")
        # Deterministic guard for the repeated regression even when facts=[] or prose bypasses it.
        # Only explicit user device assignment or actual device observations can establish device ID.
        device_values = self.user["device_id"] | self.observations.get("device_id", set())
        text = "\n".join([answer_text, *actions])
        pattern = (
            r"(?:设备(?:标识|编号|ID)|故障机)[^\n。；;]{0,45}?(E\d+)(?![A-Za-z0-9])"
            r"|设备\s*(?:(?:确为|为|是|[:：])\s*)?(E\d+)(?![A-Za-z0-9])"
        )
        for match in re.finditer(pattern, text, re.I):
            value = match[1] or match[2]
            # “新设备报错E102” does not assign E102 to device_id.
            phrase = match[0]
            if re.search(r"(?:报错|错误码|提示|报)\s*(?:为|是|[:：])?\s*" + re.escape(value), phrase, re.I):
                continue
            if value not in device_values:
                raise FactReferenceError(
                    "FACT_DEVICE_ID_UNSUPPORTED",
                    "answer/steps.action.device_id",
                    f"{value}没有设备身份来源。请删除设备赋值或明确写设备标识未知；不要重填facts。",
                    [row["fact_ref"] for row in fact_catalog(self)],
                )
        return self.state()


def validate_facts(facts, *, original_question=""):
    return FactLedger(original_question).validate(facts)


class FactReferenceError(DomainError):
    def __init__(self, code, path, message, allowed):
        super().__init__(code)
        self.detail = {"path": path, "message": message, "allowed_fact_refs": allowed}


def fact_catalog(ledger):
    import hashlib
    import json

    rows = ledger.state()
    for row in rows:
        digest = hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:10]
        row["fact_ref"] = f"F-{row['field']}-{digest}"
    return rows


def resolve_fact_refs(ledger, refs, *, require_resolved=False, path="fact_refs"):
    catalog = {row["fact_ref"]: row for row in fact_catalog(ledger)}
    allowed = list(catalog)
    if len(refs) != len(set(refs)):
        raise FactReferenceError("FACT_REF_DUPLICATE", path, "同一事实编号只引用一次。", allowed)
    result = []
    for i, ref in enumerate(refs):
        if ref not in catalog:
            raise FactReferenceError(
                "FACT_REF_INVALID", f"{path}.{i}", "编号不属于当前账本；请使用最新编号。", allowed
            )
        row = catalog[ref]
        if require_resolved and row["status"] in {"unknown", "conflicting"}:
            raise FactReferenceError(
                "FACT_REQUIREMENT_UNRESOLVED",
                f"{path}.{i}",
                f"{row['field']}尚未确认；删除依赖该值的确定动作或先澄清。",
                allowed,
            )
        result.append(row)
    return result
