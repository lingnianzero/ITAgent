"""Task-scoped conversation history and a bounded context projection for each ask."""

import json
import re
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from sqlite3 import Row

from it_helpdesk.contracts import DomainError, TicketPayload, TicketProposal
from it_helpdesk.facts import user_facts
from it_helpdesk.storage import TaskStore, connect, transaction

RECENT_TURNS = 4
RECENT_ATTEMPTS = 12
MAX_QUESTION_CHARS = 4000
MAX_STORED_ANSWER_CHARS = 4000
# Demo correction grammar: “不是 Windows 11，是 macOS”. Unmarked multiple values stay ambiguous.
NEGATED_CLAUSE = re.compile(r"(?:^|(?<=[，,。；;]))\s*不是[^，,。；;]+")
DEVICE_FIELDS = ("device_id", "os", "client_version", "error_code")
SHORT_REPLIES = {
    "client_version": re.compile(r"[vV]?(\d+(?:\.\d+)+)[。.]?"),
    "error_code": re.compile(r"([EA]\d+)[。.]?", re.I),
}


class AttemptOutcome(StrEnum):
    failed = "failed"
    succeeded = "succeeded"
    unknown = "unknown"


class RegistrationStatus(StrEnum):
    registered = "registered"
    unregistered = "unregistered"
    unavailable = "unavailable"


@dataclass(frozen=True)
class ReportedAttempt:
    step: str
    outcome: AttemptOutcome
    registration_status: RegistrationStatus | None = None

    def record(self) -> dict:
        return {key: value for key, value in asdict(self).items() if value is not None}


@dataclass(frozen=True)
class CompletedTurn:
    turn_id: int
    answer: str
    ticket_draft: dict | None


@dataclass(frozen=True)
class TaskRecall:
    context_revision: int
    user_facts: dict[str, list[str]]
    first_question: str | None
    recent_turns: list[dict]
    reported_attempts: list[dict]
    current_issue_attempts: list[dict] = field(default_factory=list)

    def prompt_data(self) -> dict:
        return {
            "first_question": self.first_question[:800] if self.first_question else None,
            "recent_turns": [
                {
                    "user": turn["question"][:800],
                    "assistant": turn["answer"][:900] if turn["backend"] == "live" else None,
                }
                for turn in self.recent_turns
            ],
            "user_reported_attempts": self.reported_attempts,
        }

    def ticket_payload(
        self, proposal: TicketProposal, question: str, current_evidence: list[str]
    ) -> TicketPayload:
        known = {key: values[0] for key, values in self.user_facts.items() if len(values) == 1}
        facts = [
            f"{label}：{known[key]}"
            for key, label in (("os", "系统"), ("client_version", "客户端版本"), ("error_code", "错误码"))
            if key in known
        ]
        description = [f"用户最初描述：{(self.first_question or question)[:2000]}"]
        if self.first_question and question != self.first_question:
            description.append(f"用户最新反馈：{question[:1500]}")
        if facts:
            description.append("用户报告环境：" + "，".join(facts))
        statuses = {"failed": "失败", "succeeded": "成功", "unknown": "结果未知"}
        registration_labels = {
            "registered": "已登记",
            "unregistered": "未登记",
            "unavailable": "看不到登记状态",
        }
        attempts = []
        for row in self.reported_attempts:
            outcome = registration_labels.get(row.get("registration_status"), statuses[row["outcome"]])
            attempts.append(f"{row['step']}（{outcome}）")
        evidence = [*current_evidence]
        for turn in reversed(self.recent_turns):
            evidence.extend(turn["evidence_ids"])
        return TicketPayload(
            **proposal.model_dump(),
            description="\n\n".join(description),
            device_id=known.get("device_id"),
            attempted_steps=list(dict.fromkeys(attempts)),
            evidence_ids=list(dict.fromkeys(evidence))[:30],
        )

    def search_query(self, question: str) -> str:
        effective = [values[0] for values in self.user_facts.values() if len(values) == 1]
        previous = [t["question"][:400] for t in self.recent_turns[-2:]]
        initial = [self.first_question[:400]] if self.first_question else []
        return "\n".join(dict.fromkeys([question, *effective, *initial, *previous]))


def extract_context_facts(text: str) -> dict[str, set[str]]:
    facts = user_facts(text)
    os_names = {"macos": "macOS", "linux": "Linux"}
    facts["os"] = {os_names.get(value.lower(), " ".join(value.title().split())) for value in facts["os"]}
    facts["error_code"] = {value.upper() for value in facts["error_code"]}
    return facts


def update_context(previous: dict[str, list[str]], question: str, reset: bool) -> tuple[dict, bool]:
    negated = extract_context_facts("，".join(NEGATED_CLAUSE.findall(question)))
    current = extract_context_facts(NEGATED_CLAUSE.sub("", question))
    remaining = {field: set(values) - negated[field] for field, values in previous.items()}
    device_changed = reset or any(
        previous.get(field)
        and (
            remaining[field] != set(previous[field])
            or (len(current[field]) == 1 and current[field].isdisjoint(previous[field]))
        )
        for field in ("device_id", "os")
    )
    if device_changed:
        for field in DEVICE_FIELDS:
            remaining.pop(field, None)
    effective = {
        field: sorted(current[field] or remaining.get(field, ()))
        for field in current
        if current[field] or remaining.get(field)
    }
    return effective, device_changed


class TaskMemory:
    """Use the application DB and the same owner-scoped task identity as writes."""

    def __init__(self, directory: Path, task_id: str, user: str):
        store = TaskStore(directory)
        self.task = store.get_task(task_id, user)
        self.path = store.path

    def regeneration_target(self, turn_id: int, latest_turn_id: int) -> tuple[Row, bool]:
        with connect(self.path) as db:
            row = db.execute(
                """SELECT t.*, d.details,
                          (SELECT max(turn_id) FROM task_turns WHERE task_id=t.task_id) AS latest_turn_id,
                          EXISTS(SELECT 1 FROM ticket_drafts
                                 WHERE task_id=t.task_id AND turn_id>=t.turn_id
                                 AND operation_id IS NOT NULL) AS has_authorized_draft
                   FROM task_turns t LEFT JOIN turn_details d USING(turn_id)
                   WHERE t.task_id=? AND t.turn_id=?""",
                (self.task["task_id"], turn_id),
            ).fetchone()
            if row is None or row["latest_turn_id"] != latest_turn_id:
                raise DomainError("TURN_NO_LONGER_LATEST")
            if row["has_authorized_draft"]:
                raise DomainError("TURN_ALREADY_AUTHORIZED")
            details = json.loads(row["details"] or "{}")
            if "reset_context" in details:
                return row, details["reset_context"]
            previous = db.execute(
                "SELECT context_revision, user_facts FROM task_turns "
                "WHERE task_id=? AND turn_id<? ORDER BY turn_id DESC LIMIT 1",
                (self.task["task_id"], turn_id),
            ).fetchone()
        # Older turns stored the revision but lacked the explicit reset flag.
        if previous and row["context_revision"] != previous["context_revision"]:
            _, naturally_changed = update_context(json.loads(previous["user_facts"]), row["question"], False)
            return row, not naturally_changed
        return row, False

    def recall(
        self,
        question: str = "",
        *,
        reset: bool = False,
        attempt: ReportedAttempt | None = None,
        replace: Row | None = None,
    ) -> TaskRecall:
        task_id = self.task["task_id"]
        before = replace["turn_id"] if replace is not None else None
        with connect(self.path) as db:
            db.execute("BEGIN")
            latest = db.execute(
                "SELECT turn_id, context_revision, user_facts FROM task_turns "
                "WHERE task_id=? AND (? IS NULL OR turn_id<?) ORDER BY turn_id DESC LIMIT 1",
                (task_id, before, before),
            ).fetchone()
            previous = json.loads(latest["user_facts"]) if latest else {}
            facts, changed = update_context(previous, question, reset)
            if latest and not changed:
                for field, pattern in SHORT_REPLIES.items():
                    if match := pattern.fullmatch(question.strip()):
                        self.apply_short_reply(db, latest["turn_id"], facts, field, match[1].upper())
            revision = latest["context_revision"] + int(changed) if latest else 1
            scope = (task_id, revision, before, before)
            first = db.execute(
                "SELECT question FROM task_turns WHERE task_id=? AND context_revision=? "
                "AND (? IS NULL OR turn_id<?) "
                "ORDER BY turn_id LIMIT 1",
                scope,
            ).fetchone()
            recent = db.execute(
                """SELECT turn_id, question, backend, answer, evidence_ids, reported_attempt, created_at
                FROM task_turns WHERE task_id=? AND context_revision=?
                AND (? IS NULL OR turn_id<?) ORDER BY turn_id DESC LIMIT ?""",
                (*scope, RECENT_TURNS),
            ).fetchall()
            attempted = db.execute(
                """SELECT turn_id, reported_attempt FROM task_turns
                WHERE task_id=? AND context_revision=? AND (? IS NULL OR turn_id<?)
                AND reported_attempt IS NOT NULL
                ORDER BY turn_id DESC LIMIT ?""",
                (*scope, RECENT_ATTEMPTS - int(attempt is not None)),
            ).fetchall()
            # A version or error change can start a different issue on the same device.
            boundary = (
                db.execute(
                    """SELECT coalesce(max(turn_id), 0) FROM task_turns WHERE task_id=?
                AND context_revision=? AND (? IS NULL OR turn_id<?)
                AND (json_extract(user_facts, '$.client_version') IS NOT json(?)
                  OR json_extract(user_facts, '$.error_code') IS NOT json(?))""",
                    (
                        *scope,
                        *(
                            json.dumps(facts[key]) if key in facts else None
                            for key in ("client_version", "error_code")
                        ),
                    ),
                ).fetchone()[0]
                if attempted
                else 0
            )
        turns = [
            {
                **dict(row),
                "evidence_ids": json.loads(row["evidence_ids"]),
                "reported_attempt": json.loads(row["reported_attempt"]) if row["reported_attempt"] else None,
            }
            for row in reversed(recent)
        ]
        attempts = [json.loads(row["reported_attempt"]) for row in reversed(attempted)]
        issue_attempts = [
            item for row, item in zip(reversed(attempted), attempts, strict=True) if row["turn_id"] > boundary
        ]
        if attempt is not None:
            attempts.append(attempt.record())
            issue_attempts.append(attempt.record())
        return TaskRecall(
            revision, facts, first["question"] if first else None, turns, attempts, issue_attempts
        )

    @staticmethod
    def apply_short_reply(db, turn_id: int, facts: dict, field: str, value: str) -> None:
        """A bare value can answer only the preceding turn's explicit clarification."""
        # Schemas predating turn_details have no pending clarification to resolve.
        if db.execute("PRAGMA user_version").fetchone()[0] < 4:
            return
        row = db.execute("SELECT details FROM turn_details WHERE turn_id=?", (turn_id,)).fetchone()
        if row and field in json.loads(row["details"]).get("clarification_fields", []):
            facts[field] = [value]

    def history(self) -> list[dict]:
        """Recent display history across context revisions; model recall stays scoped to the active device."""
        with connect(self.path) as db:
            rows = db.execute(
                """SELECT t.turn_id, t.context_revision, t.question, t.answer, t.backend,
                          t.evidence_ids, t.reported_attempt, d.details
                   FROM task_turns t LEFT JOIN turn_details d USING(turn_id)
                   WHERE t.task_id=? ORDER BY t.turn_id DESC LIMIT 50""",
                (self.task["task_id"],),
            ).fetchall()
        return [
            {
                **{key: row[key] for key in ("turn_id", "context_revision", "question", "answer", "backend")},
                "evidence_ids": json.loads(row["evidence_ids"]),
                "reported_attempt": json.loads(row["reported_attempt"]) if row["reported_attempt"] else None,
                **(json.loads(row["details"]) if row["details"] else {}),
            }
            for row in reversed(rows)
        ]

    def append(
        self,
        question: str,
        reply: dict,
        recall: TaskRecall,
        attempt: ReportedAttempt | None,
        *,
        ticket: TicketPayload | None = None,
        replace: Row | None = None,
        reset_context: bool | None = None,
    ) -> CompletedTurn:
        """Commit the turn and its draft together. The caller holds the task lock from recall to append."""
        with connect(self.path) as db, transaction(db):
            answer = reply["answer"]
            has_action = ticket is not None and TaskStore.has_ticket_action(db, self.task["task_id"])
            if ticket is not None:
                answer = (
                    "该任务已有建单动作，可用 resume 查询或恢复。"
                    if has_action
                    else "已拟定工单草稿，确认具体内容后可提交。"
                )
            cursor = db.execute(
                """INSERT INTO task_turns(task_id, context_revision, question, backend, answer,
                evidence_ids, user_facts, reported_attempt, created_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, COALESCE(?, CURRENT_TIMESTAMP))""",
                (
                    self.task["task_id"],
                    recall.context_revision,
                    question,
                    reply["backend"],
                    answer[:MAX_STORED_ANSWER_CHARS],
                    json.dumps(reply["evidence_ids"], ensure_ascii=False),
                    json.dumps(recall.user_facts, ensure_ascii=False),
                    json.dumps(attempt.record(), ensure_ascii=False) if attempt else None,
                    replace["created_at"] if replace is not None else None,
                ),
            )
            turn_id = cursor.lastrowid
            details = {
                key: reply[key]
                for key in (
                    "evidence",
                    "feedback_steps",
                    "elapsed_seconds",
                    "disposition",
                    "service_observation",
                    "decision_trace",
                    "feedback_kind",
                )
                if key in reply
            }
            if reply.get("clarification_fields"):
                details["clarification_fields"] = reply["clarification_fields"]
            if reset_context is not None:
                details["reset_context"] = reset_context
            if details:
                db.execute("INSERT INTO turn_details VALUES(?, ?)", (turn_id, json.dumps(details)))
            if replace is not None:
                # Insert first so stale clients cannot reuse the ID of the superseded turn.
                bounds = (self.task["task_id"], replace["turn_id"], turn_id)
                db.execute(
                    "DELETE FROM ticket_drafts WHERE task_id=? AND turn_id>=? AND turn_id<? "
                    "AND operation_id IS NULL",
                    bounds,
                )
                db.execute(
                    "DELETE FROM turn_details WHERE turn_id IN "
                    "(SELECT turn_id FROM task_turns WHERE task_id=? AND turn_id>=? AND turn_id<?)",
                    bounds,
                )
                db.execute("DELETE FROM task_turns WHERE task_id=? AND turn_id>=? AND turn_id<?", bounds)
            draft = (
                TaskStore.save_ticket_draft(db, self.task["task_id"], turn_id, ticket)
                if ticket is not None and not has_action
                else None
            )
        return CompletedTurn(turn_id, answer, draft)
