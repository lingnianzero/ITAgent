"""Every candidate claim must be checked; source parents are resolved by the application."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from it_helpdesk.contracts import DomainError


class ClaimCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claim_ref: str = Field(min_length=1)
    assessment: Literal["supported", "conflict", "uncertain"]
    source_span_refs: list[str] = Field(max_length=12)
    reason: str = Field(min_length=1, max_length=900)
    impact: str = Field(min_length=1, max_length=500)
    suggested_task: str = Field(min_length=1, max_length=700)

    @model_validator(mode="after")
    def source_required(self):
        if self.assessment != "uncertain" and not self.source_span_refs:
            raise ValueError("Supported/conflicting claims require exact source references")
        if len(self.source_span_refs) != len(set(self.source_span_refs)):
            raise ValueError("Repeated source references")
        return self


class ReviewChecks(BaseModel):
    model_config = ConfigDict(extra="forbid")
    checks: list[ClaimCheck] = Field(min_length=1, max_length=51)


def resolve_checks(value, claims, evidence, spans):
    review = ReviewChecks.model_validate(value)
    refs = [c.claim_ref for c in review.checks]
    if len(refs) != len(set(refs)) or set(refs) != set(claims):
        raise DomainError("REVIEW_COVERAGE_INVALID")
    resolved, issues = [], []
    for check in review.checks:
        if any(ref not in spans for ref in check.source_span_refs):
            raise DomainError("REVIEW_SPAN_INVALID")
        sources = [
            {"span_ref": ref, "evidence_id": evidence[spans[ref]["evidence_ref"]], "text": spans[ref]["text"]}
            for ref in check.source_span_refs
        ]
        ids = list(dict.fromkeys(source["evidence_id"] for source in sources))
        row = {
            **check.model_dump(),
            "claim": claims[check.claim_ref],
            "evidence_ids": ids,
            "source_passages": sources,
        }
        resolved.append(row)
        if check.assessment != "supported":
            issues.append(
                {
                    "claim": row["claim"],
                    "claim_ref": check.claim_ref,
                    "evidence_ids": ids,
                    "category": "blocking" if check.assessment == "conflict" else "context_needed",
                    "severity": "error" if check.assessment == "conflict" else "warning",
                    "kind": "other",
                    "issue": check.reason,
                    "impact": check.impact,
                    "suggested_task": check.suggested_task,
                    "conflict_sources": sources,
                }
            )
    statuses = {check.assessment for check in review.checks}
    verdict = "revise" if "conflict" in statuses else "clarify" if "uncertain" in statuses else "approve"
    return {"verdict": verdict, "issues": issues, "checks": resolved}
