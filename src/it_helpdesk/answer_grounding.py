"""Conservative source extraction and explicit, bounded retrieval conclusions."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from it_helpdesk.contracts import DomainError
from it_helpdesk.source_spans import resolve_spans


class SupportedStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    required_fact_refs: list[str] = Field(default_factory=list, max_length=6)
    action: str | None = Field(default=None, min_length=1)
    evidence_id: str = Field(min_length=1)
    source_span_ids: list[str] = Field(min_length=1, max_length=20)
    required_facts: list[
        Literal["device_id", "error_code", "os", "client_version", "product", "attempted_step"]
    ] = Field(default_factory=list, max_length=6)


class KnowledgeConclusion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["not_assessed", "evidence_available", "not_found", "conditions_needed", "query_failed"]
    missing_conditions: list[Literal["os", "client_version", "product"]] = Field(default_factory=list)


# Guard observed failure phrasings; this is not a general semantic entailment classifier.
ABSENCE = re.compile(
    r"(?:知识库|资料库|手册|文档|E\d+).{0,24}(?:不存在|没有|未收录|无专属|无相关|无对应|未定义)"
    r"|(?:没有|不存在|无专属|无相关|无对应).{0,16}(?:资料|文档|定义|手册|流程)"
    r"|(?:no|without)\s+(?:dedicated\s+|relevant\s+)?(?:documentation|documents|manuals)"
    r"|(?:knowledge\s*base).{0,24}(?:does not|doesn.t|no |lacks)",
    re.I,
)


def retrieval_assessment(result, operation="search"):
    if not result.get("ok"):
        return {
            "state": "query_failed",
            "operation": operation,
            "absence_proven": False,
            "error_code": result.get("error_code"),
            "notice": "查询未完成，不能判断是否有资料。",
        }
    data = result["data"]
    count = len(data.get("evidence", []))
    return {
        "state": "evidence_available" if count else "not_found",
        "operation": operation,
        "absence_proven": False,
        "returned_count": count,
        "scope": "current_request_candidates_and_filters_only",
        "notice": (
            "本次返回证据；相关性及适用条件仍需核对，不能证明资料库的全部覆盖。"
            if count
            else "本次查询未找到适用证据；不等于知识库不存在资料，不能据此断言错误码未定义。"
        ),
    }


def validate_and_render(answer, session, *, contextual=False):
    conclusion = answer.knowledge_conclusion
    state = conclusion.status
    if state == "not_found" and session.latest_assessment.get("state") != "not_found":
        raise DomainError("RETRIEVAL_STATE_MISMATCH")
    if state == "query_failed" and session.latest_assessment.get("state") != "query_failed":
        raise DomainError("RETRIEVAL_STATE_MISMATCH")
    if state == "evidence_available" and not session.records:
        raise DomainError("RETRIEVAL_STATE_MISMATCH")
    if state == "not_assessed" and session.latest_assessment:
        raise DomainError("RETRIEVAL_STATE_MISMATCH")
    if state == "conditions_needed" and not conclusion.missing_conditions:
        raise DomainError("MISSING_CONDITIONS_REQUIRED")
    # Never certify unknown environment automatically. The listed conditions are a model request,
    # not a parser-derived assertion about the user's original text.
    notices = {
        "not_assessed": "",
        "evidence_available": "",
        "not_found": "本次查询未找到适用证据；不代表知识库不存在资料。",
        "conditions_needed": "请确认以下适用条件："
        + "、".join(conclusion.missing_conditions)
        + "。条件未确认前，不确定适用流程。",
        "query_failed": "最近一次知识查询未完成，当前不能判断是否有适用资料。",
    }
    # Allow explicit disclaimers of absence, while blocking unqualified existence claims.
    absence_claim = any(
        not re.search(
            r"(?:不代表|不等于|不能说明|不能证明|不能断言|不能声称)[：:‘'“\"]?$",
            answer.answer[max(0, match.start() - 12) : match.start()],
        )
        for match in ABSENCE.finditer(answer.answer)
    )
    if absence_claim:
        raise DomainError("UNSUPPORTED_KNOWLEDGE_ABSENCE")
    if not answer.answer.strip() and not answer.is_next_step:
        raise DomainError("ANSWER_TEXT_REQUIRED")
    if answer.answer_kind != "procedure":
        if answer.steps:
            raise DomainError("STEPS_REQUIRE_PROCEDURE")
        return "\n\n".join(x for x in (notices[state], answer.answer) if x)
    if not answer.steps:
        raise DomainError("SUPPORTED_STEPS_REQUIRED")
    if answer.is_next_step and len(answer.steps) != 1:
        raise DomainError("NEXT_STEP_REQUIRES_ONE_ACTION")
    rendered, rendered_ids = [], set()
    for step in answer.steps:
        if step.evidence_id not in answer.evidence_ids:
            raise DomainError("STEP_CITATION_REQUIRED")
        record = session.records.get(step.evidence_id)
        if record is None or record[1].get("source_kind") != "manual":
            raise DomainError("STEP_SOURCE_INVALID")
        item = record[1]
        flow_id = item["metadata"].get("flow_id")
        if flow_id not in answer.procedure_flow_ids or not session.has_complete_read(flow_id):
            raise DomainError("FLOW_READ_REQUIRED")
        resolve_spans(item, session.index_version, step.source_span_ids)
        # Render the whole cited block, not a selectively quoted imperative. This preserves
        # neighbouring preconditions, negative instructions and table headers verbatim.
        if not answer.is_next_step and step.evidence_id not in rendered_ids:
            rendered.append(f"原文块：\n{item['content']}\n引用：{step.evidence_id}")
            rendered_ids.add(step.evidence_id)
    if contextual:
        if any(not (step.action or "").strip() for step in answer.steps):
            raise DomainError("CONTEXTUAL_ACTION_REQUIRED")
        # Candidate output is returned only after a separate reviewer approves it.
        if answer.is_next_step:
            return answer.steps[0].action.strip()
        return "\n\n".join(
            part
            for part in (
                notices[state],
                answer.answer,
                "\n".join(
                    f"{i}. {step.action} [依据：{step.evidence_id}]" for i, step in enumerate(answer.steps, 1)
                ),
            )
            if part
        )
    if answer.is_next_step:
        return "暂时无法确认适用的下一步。可展开证据核对手册。"
    # Free-form answer is deliberately excluded from the final procedure, so unsupported actions
    # cannot be smuggled into a preface/conclusion alongside valid structured steps.
    scopes = []
    for fid in answer.procedure_flow_ids:
        members = [r[1] for r in session.records.values() if r[1]["metadata"].get("flow_id") == fid]
        if members:
            meta = members[0]["metadata"]
            scopes.append(
                f"{fid}：产品 {meta.get('product')}；系统 {meta.get('os') or '通用'}；"
                f"客户端版本 {meta.get('client_version') or '通用'}"
            )
    return "\n\n".join(
        part
        for part in (
            notices[state],
            "以下为已完整读取业务单元的原文摘录；保留原文条件、否定和表头。",
            "\n".join(scopes),
            *rendered,
            "完整原文覆盖不等于这些摘录涵盖全部操作；资料为合成演示资料。",
        )
        if part
    )
