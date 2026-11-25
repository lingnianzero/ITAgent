import json
from contextlib import asynccontextmanager

import pytest
from langchain_core.messages import AIMessage

from it_helpdesk import llm
from it_helpdesk.answer_grounding import retrieval_assessment, validate_and_render
from it_helpdesk.contracts import DomainError
from it_helpdesk.retrieval import KnowledgeService, build_index
from it_helpdesk.session_evidence import SessionEvidence
from it_helpdesk.source_spans import source_spans


@pytest.fixture
def grounded(settings):
    build_index(settings)
    knowledge = KnowledgeService(settings)
    full = knowledge.get_business_flow("handbook-software:license", knowledge.directory.name)
    cache = SessionEvidence()
    cache.deliver({"ok": True, "data": full}, "flow_read")
    eid = full["evidence"][0]["evidence_id"]
    return cache, full, eid


def submission(eid, **updates):
    value = {
        "answer": "根据资料说明。",
        "evidence_ids": [eid],
        "knowledge_conclusion": {"status": "evidence_available"},
    }
    value.update(updates)
    return llm.Answer.model_validate(value)


def check_error(code, fn):
    with pytest.raises(DomainError) as exc:
        fn()
    assert exc.value.code == code


def test_unsupported_license_operation_cannot_pass_as_grounded_step(grounded):
    cache, full, eid = grounded
    answer = submission(
        eid,
        answer_kind="procedure",
        procedure_flow_ids=["handbook-software:license"],
        steps=[{"evidence_id": eid, "source_span_ids": ["invented-relogin"]}],
    )
    check_error("SOURCE_SPAN_INVALID", lambda: validate_and_render(answer, cache))


def test_procedure_renders_only_source_and_drops_unsupported_preface(grounded):
    cache, full, eid = grounded
    span = next(
        s for s in source_spans(full["evidence"][0], cache.index_version) if "提示数量不足" in s["text"]
    )
    answer = submission(
        eid,
        answer="请先退出重新登录以拉取授权。",
        answer_kind="procedure",
        procedure_flow_ids=["handbook-software:license"],
        steps=[{"evidence_id": eid, "source_span_ids": [span["span_id"]]}],
    )
    rendered = validate_and_render(answer, cache)
    assert "退出重新登录" not in rendered
    assert "| 情况 | 应确认的信息 | 不能声称 |" in rendered
    assert "自动释放他人许可证" in rendered
    assert "注意事项：" in rendered
    assert full["evidence"][0]["content"] in rendered


def test_partial_negative_sentence_cannot_be_extracted_as_positive_action(grounded):
    cache, full, eid = grounded
    answer = submission(
        eid,
        answer_kind="procedure",
        procedure_flow_ids=["handbook-software:license"],
        steps=[{"evidence_id": eid, "source_span_ids": ["自动释放他人许可证"]}],
    )
    check_error("SOURCE_SPAN_INVALID", lambda: validate_and_render(answer, cache))


@pytest.mark.parametrize(
    "claim",
    [
        "E102在知识库中没有专属定义。",
        "知识库没有E102资料。",
        "没有对应的排障资料。",
        "The knowledge base does not contain E102.",
    ],
)
def test_e102_no_hit_does_not_justify_catalog_absence(grounded, claim):
    cache, full, eid = grounded
    cache.latest_assessment = retrieval_assessment({"ok": True, "data": {"evidence": []}})
    check_error(
        "UNSUPPORTED_KNOWLEDGE_ABSENCE",
        lambda: validate_and_render(
            submission(eid, answer=claim, knowledge_conclusion={"status": "not_found"}), cache
        ),
    )


def test_empty_hit_failed_query_and_unknown_environment_have_distinct_outputs(grounded):
    cache, full, eid = grounded
    empty = {"ok": True, "data": {"evidence": [], "bridge": {"index_version": cache.index_version}}}
    data = cache.deliver(empty)["data"]
    assert data["retrieval_assessment"]["state"] == "not_found"
    assert data["retrieval_assessment"]["absence_proven"] is False
    rendered = validate_and_render(
        submission(eid, answer="请补充完整错误提示。", knowledge_conclusion={"status": "not_found"}), cache
    )
    assert "本次查询未找到适用证据" in rendered
    failed = cache.deliver({"ok": False, "error_code": "MCP_TOOL_ERROR"})
    assert failed["retrieval_assessment"]["state"] == "query_failed"
    assert "查询未完成" in validate_and_render(
        submission(eid, knowledge_conclusion={"status": "query_failed"}), cache
    )
    check_error(
        "RETRIEVAL_STATE_MISMATCH",
        lambda: validate_and_render(submission(eid, knowledge_conclusion={"status": "not_found"}), cache),
    )
    ask = submission(
        eid,
        answer_kind="clarification",
        knowledge_conclusion={"status": "conditions_needed", "missing_conditions": ["os", "client_version"]},
    )
    assert "条件未确认" in validate_and_render(ask, cache)
    check_error(
        "MISSING_CONDITIONS_REQUIRED",
        lambda: validate_and_render(
            submission(eid, knowledge_conclusion={"status": "conditions_needed"}), cache
        ),
    )


def test_missing_steps_citations_and_incomplete_read_are_rejected(grounded):
    cache, full, eid = grounded
    check_error(
        "SUPPORTED_STEPS_REQUIRED",
        lambda: validate_and_render(submission(eid, answer_kind="procedure"), cache),
    )
    args = {
        "answer_kind": "procedure",
        "procedure_flow_ids": ["handbook-software:license"],
        "steps": [
            {
                "evidence_id": eid,
                "source_span_ids": [source_spans(full["evidence"][0], cache.index_version)[0]["span_id"]],
            }
        ],
    }
    check_error(
        "NEXT_STEP_REQUIRES_ONE_ACTION",
        lambda: validate_and_render(
            submission(eid, **{**args, "response_scope": "next_step", "steps": args["steps"] * 2}),
            cache,
        ),
    )
    value = submission(eid, **args)
    value.evidence_ids = []
    check_error("STEP_CITATION_REQUIRED", lambda: validate_and_render(value, cache))
    cache.complete_reads.clear()
    check_error("FLOW_READ_REQUIRED", lambda: validate_and_render(submission(eid, **args), cache))


async def test_live_loop_rejects_absence_then_accepts_corrected_clarification(settings, monkeypatch):
    calls, rejected = 0, []

    class Model:
        def bind_tools(self, schemas):
            return self

        async def ainvoke(self, messages):
            nonlocal calls
            calls += 1
            if calls == 1:
                name, args = "search_knowledge", {"query": "E102"}
            else:
                if calls == 3:
                    rejected.append(json.loads(messages[-1].content)["error_code"])
                name, args = (
                    "submit_answer",
                    {
                        "answer": "E102在知识库中没有专属定义。"
                        if calls == 2
                        else "请提供系统和客户端版本。",
                        "answer_kind": "clarification",
                        "knowledge_conclusion": {"status": "not_found"},
                    },
                )
            return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": str(calls)}])

    @asynccontextmanager
    async def provider(_):
        yield Model()

    monkeypatch.setattr(llm, "provider", provider)

    class Tools:
        schemas = {"search_knowledge": {}}

        def model_tools(self):
            return []

        async def call(self, *args):
            return {"ok": True, "data": {"evidence": [], "bridge": {"index_version": "v1"}}}

    result = await llm.ask(settings, Tools(), "E102", backend="live", max_calls=3)
    assert rejected == ["UNSUPPORTED_KNOWLEDGE_ABSENCE"]
    assert "不代表知识库不存在" in result["answer"]
    assert result["grounding"] == "status_checked"


def test_explicit_disclaimer_is_not_a_positive_absence_claim(grounded):
    cache, full, eid = grounded
    rendered = validate_and_render(submission(eid, answer="本次未找到；不代表知识库不存在资料。"), cache)
    assert "不代表知识库不存在资料" in rendered


def test_status_cannot_claim_success_without_any_evidence_or_hide_performed_query():
    cache = SessionEvidence()
    check_error("RETRIEVAL_STATE_MISMATCH", lambda: validate_and_render(submission("unknown"), cache))
    cache.deliver({"ok": False, "error_code": "FAILED"})
    check_error("RETRIEVAL_STATE_MISMATCH", lambda: validate_and_render(llm.Answer(answer="尚未查询"), cache))
    cache.reset()
    assert not cache.latest_assessment
