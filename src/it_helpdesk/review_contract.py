"""Model-facing findings only. Verdicts and real evidence IDs are application-owned."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from it_helpdesk.contracts import DomainError


class ReviewFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: Literal["blocking", "suggestion", "context_needed"]
    claim_ref: str = Field(min_length=1)
    evidence_refs: list[str] = Field(max_length=12)
    conflict_span_refs: list[str] = Field(max_length=12)
    kind: Literal[
        "unsupported",
        "applicability",
        "user_constraint",
        "repeated_failed_step",
        "missing_condition",
        "false_execution",
        "escalation",
        "other",
    ]
    reason: str = Field(min_length=1, max_length=1200)
    impact: str = Field(min_length=1, max_length=600)
    suggested_task: str = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def concrete_basis(self):
        if self.category == "blocking" and (not self.evidence_refs or not self.conflict_span_refs):
            raise ValueError("Blocking findings require source and conflict references plus concrete impact")
        return self


class ReviewFindings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    issues: list[ReviewFinding] = Field(max_length=5)


def resolve_findings(value, claims, evidence, spans):
    """Reject invented aliases. Never turn invalid outputs into approvals."""
    findings = ReviewFindings.model_validate(value)
    issues = []
    for f in findings.issues:
        if f.claim_ref not in claims:
            raise DomainError("REVIEW_CLAIM_INVALID")
        if any(ref not in evidence for ref in f.evidence_refs):
            raise DomainError("REVIEW_CITATION_INVALID")
        if any(ref not in spans for ref in f.conflict_span_refs):
            raise DomainError("REVIEW_SPAN_INVALID")
        if any(spans[ref]["evidence_ref"] not in f.evidence_refs for ref in f.conflict_span_refs):
            raise DomainError("REVIEW_SPAN_SOURCE_MISMATCH")
        sources = [
            {"span_ref": ref, "evidence_id": evidence[spans[ref]["evidence_ref"]], "text": spans[ref]["text"]}
            for ref in f.conflict_span_refs
        ]
        issues.append(
            {
                "category": f.category,
                "claim": claims[f.claim_ref],
                "claim_ref": f.claim_ref,
                "evidence_ids": [evidence[ref] for ref in f.evidence_refs],
                "severity": "error" if f.category == "blocking" else "warning",
                "kind": f.kind,
                "issue": f.reason,
                "impact": f.impact,
                "conflict_sources": sources,
                "suggested_task": f.suggested_task,
            }
        )
    categories = {f.category for f in findings.issues}
    verdict = (
        "revise" if "blocking" in categories else "clarify" if "context_needed" in categories else "approve"
    )
    return {"verdict": verdict, "issues": issues}
