"""Application use cases shared by CLI, Web and scenario tests."""

import json
from dataclasses import asdict
from time import perf_counter
from typing import Literal

from pydantic import Field, model_validator

from it_helpdesk.account_followup import AccountRoute, answer_account, route_account
from it_helpdesk.accounts import validate_user
from it_helpdesk.config import Settings
from it_helpdesk.contracts import StrictModel, TicketProposal
from it_helpdesk.llm import DEFAULT_MAX_CALLS, EvaluationMode, ask
from it_helpdesk.mcp_client import MCPTools
from it_helpdesk.software_followup import answer_software, select_software_guide
from it_helpdesk.storage import TaskStore, initialize_application_database, task_lock
from it_helpdesk.task_memory import (
    MAX_QUESTION_CHARS,
    AttemptOutcome,
    RegistrationStatus,
    ReportedAttempt,
    TaskMemory,
)
from it_helpdesk.vpn_followup import REGISTRATION_CHECK, Route, answer_followup, route_followup
from it_helpdesk.workflow import Application


class AskRequest(StrictModel):
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    attempted_step: str | None = Field(default=None, min_length=1, max_length=500)
    outcome: AttemptOutcome | None = None
    registration_status: RegistrationStatus | None = None
    reset_context: bool = False

    @model_validator(mode="after")
    def outcome_requires_step(self):
        if self.registration_status is not None and (
            self.attempted_step is not None or self.outcome is not None
        ):
            raise ValueError("registration_status is recorded separately from operation results")
        if self.outcome is not None and self.attempted_step is None:
            raise ValueError("outcome requires attempted_step")
        return self


class Helpdesk:
    def __init__(self, settings: Settings, user: str):
        self.settings, self.user = settings, validate_user(user, settings.app_data_dir)
        settings.initialize()
        initialize_application_database(settings.app_data_dir)
        self.store = TaskStore(settings.app_data_dir)

    def new_task(self):
        return self.store.new_task(self.user)

    def tasks(self):
        return self.store.list_tasks(self.user, summaries=True)

    def task(self, task_id: str, *, history=False):
        memory = TaskMemory(self.settings.app_data_dir, task_id, self.user)
        response = {**memory.task, **asdict(memory.recall())}
        draft = self.store.ticket_draft(task_id, self.user)
        if draft is not None:
            response["ticket_draft"] = draft
        if history:
            response["history"] = memory.history()
            response["ticket_action"] = self.store.ticket_status(task_id, self.user)
        return response

    async def ask(
        self,
        task_id: str,
        request: AskRequest,
        *,
        backend: Literal["fake", "live"] = "fake",
        max_calls: int = DEFAULT_MAX_CALLS,
        evaluation_mode: EvaluationMode | None = None,
    ) -> dict:
        attempt = (
            ReportedAttempt(request.attempted_step, request.outcome or AttemptOutcome.unknown)
            if request.attempted_step
            else None
        )
        if request.registration_status is not None:
            status = request.registration_status
            outcome = (
                AttemptOutcome.unknown
                if status == RegistrationStatus.unavailable
                else AttemptOutcome.succeeded
            )
            attempt = ReportedAttempt(REGISTRATION_CHECK, outcome, status)
        return await self._answer(
            task_id, request, attempt, backend=backend, max_calls=max_calls, evaluation_mode=evaluation_mode
        )

    async def regenerate(
        self,
        task_id: str,
        turn_id: int,
        *,
        backend: Literal["fake", "live"],
        question: str | None = None,
        latest_turn_id: int | None = None,
    ) -> dict:
        return await self._answer(
            task_id,
            AskRequest(question=question) if question is not None else None,
            None,
            backend=backend,
            replace_turn_id=turn_id,
            latest_turn_id=latest_turn_id,
        )

    async def _answer(
        self,
        task_id: str,
        request: AskRequest | None,
        attempt: ReportedAttempt | None,
        *,
        backend: Literal["fake", "live"],
        max_calls: int = DEFAULT_MAX_CALLS,
        evaluation_mode: EvaluationMode | None = None,
        replace_turn_id: int | None = None,
        latest_turn_id: int | None = None,
    ) -> dict:
        started = perf_counter()
        directory = self.settings.app_data_dir
        memory = TaskMemory(directory, task_id, self.user)
        with task_lock(directory, task_id):
            replacement = None
            if replace_turn_id is not None:
                replacement, reset = memory.regeneration_target(
                    replace_turn_id, latest_turn_id if latest_turn_id is not None else replace_turn_id
                )
                question = request.question if request is not None else replacement["question"]
                stored_attempt = replacement["reported_attempt"]
                attempt = ReportedAttempt(**json.loads(stored_attempt)) if stored_attempt else None
            else:
                assert request is not None
                question = request.question
                reset = request.reset_context
            recall = memory.recall(question, reset=reset, attempt=attempt, replace=replacement)
            use_runbooks = backend == "live" and evaluation_mode != EvaluationMode.fixed_rag
            account_route = route_account(question, recall) if use_runbooks else None
            vpn_route = route_followup(question, recall) if use_runbooks else None
            if account_route == AccountRoute.clarify:
                reply = await answer_account(None, account_route)
            elif vpn_route in (Route.clarify, Route.resolved):
                reply = await answer_followup(None, vpn_route)
            else:
                async with MCPTools(self.settings, self.user) as tools:
                    if account_route is not None:
                        reply = await answer_account(tools, account_route)
                    elif vpn_route is not None:
                        reply = await answer_followup(tools, vpn_route)
                    elif use_runbooks and (guide := select_software_guide(question, recall)) is not None:
                        reply = await answer_software(tools, guide)
                    else:
                        reply = await ask(
                            self.settings,
                            tools,
                            question,
                            backend=backend,
                            max_calls=max_calls,
                            recall=recall,
                            evaluation_mode=evaluation_mode,
                        )
            proposal = reply.pop("ticket_proposal", None)
            if "decision_source" in reply:
                reply["decision_trace"] = {
                    "source": reply["decision_source"],
                    "calls": reply["calls_used"],
                    "tools": reply["tool_trace"],
                    "outcome": "draft" if proposal else reply.get("disposition", reply.get("answer_kind")),
                    "service": reply.get("service_observation"),
                }
            ticket = (
                recall.ticket_payload(
                    TicketProposal.model_validate(proposal), question, reply["evidence_ids"]
                )
                if proposal is not None
                else None
            )
            reply["elapsed_seconds"] = perf_counter() - started
            turn = memory.append(
                question, reply, recall, attempt, ticket=ticket, replace=replacement, reset_context=reset
            )
        response = {**memory.task, **reply, "turn_id": turn.turn_id, "answer": turn.answer}
        if turn.ticket_draft is not None:
            response["ticket_draft"] = turn.ticket_draft
        return response

    async def write(self, task_id: str, *, draft_id=None, fault=None, replay=False):
        return await Application(self.settings, self.user).run(
            task_id, draft_id=draft_id, fault=fault, replay=replay
        )
