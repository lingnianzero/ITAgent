"""Shared evidence reads and response contract for handbook-driven follow-ups."""

import re

from it_helpdesk.answer_grounding import KnowledgeConclusion, validate_and_render
from it_helpdesk.llm import Answer, evidence_preview
from it_helpdesk.session_evidence import SessionEvidence
from it_helpdesk.source_spans import source_spans

UNRESOLVED = re.compile(
    r"(?:(?:还是|仍然|依旧|仍|依然|还)(?:不行|连不上|登录不了|登不上|失败|没好|没解决)|问题(?:还|仍然|仍)没解决)"
)


class Runbook:
    def __init__(self, tools):
        self.tools = tools
        self.session = SessionEvidence()
        self.trace = []

    async def call(self, name, args):
        response = await self.tools.call(name, args)
        self.trace.append({"tool": name, "error_code": response.get("error_code")})
        return response

    async def read_flow(self, flow, query, filters):
        session = self.session
        search = await self.call("search_knowledge", {"query": query, "filters": filters, "limit": 10})
        session.deliver(search)
        if search["ok"] and session.index_version:
            # The application pins the authored flow. Search provides the current index snapshot.
            args = {"flow_id": flow, "index_version": session.index_version, "filters": filters}
            session.deliver(await self.call("get_business_flow", args), "flow_read")

    def find_support(self, flow, marker):
        session = self.session
        if not session.has_complete_read(flow):
            return None
        return next(
            (
                (item, span["span_id"])
                for _, item in session.records.values()
                if item["metadata"].get("flow_id") == flow
                for span in source_spans(item, session.index_version)
                if marker in span["text"]
            ),
            None,
        )

    def reply(self, answer: Answer, *, evidence=(), disposition=None) -> dict:
        return {
            "backend": "live",
            **answer.model_dump(),
            "disposition": disposition or answer.answer_kind,
            "grounding": "runbook" if evidence else "status_checked",
            "evidence": list(evidence),
            "feedback_steps": [step.action for step in answer.steps],
            "tool_trace": list(self.trace),
            "retrieval_delivery": dict(self.session.stats),
            "reviews": [],
            "calls_used": 0,
            "decision_source": "runbook",
        }

    def next_step(self, flow, support, action):
        item, span_id = support
        evidence_id = item["evidence_id"]
        answer = Answer(
            answer="",
            answer_kind="procedure",
            response_scope="next_step",
            procedure_flow_ids=[flow],
            evidence_ids=[evidence_id],
            steps=[{"action": action, "evidence_id": evidence_id, "source_span_ids": [span_id]}],
            knowledge_conclusion=KnowledgeConclusion(status="evidence_available"),
        )
        answer.answer = validate_and_render(answer, self.session, contextual=True)
        return self.reply(answer, evidence=[evidence_preview(item)])
