import copy
import json

import pytest
from pydantic import ValidationError

from it_helpdesk.answer_grounding import SupportedStep
from it_helpdesk.contracts import DomainError
from it_helpdesk.source_spans import annotated_content, resolve_spans, source_spans


def item(text="前提：先保存工作。\n不得删除数据。\n1. 查看设置。"):
    return {"evidence_id": "E", "content": text, "metadata": {}}


def test_span_ids_are_stable_but_bound_to_evidence_version_and_full_content():
    e = item()
    before = copy.deepcopy(e)
    spans = source_spans(e, "v1")
    assert spans == source_spans(e, "v1")
    assert e == before
    assert [s["start_line"] for s in spans] == [1, 2, 3]
    assert resolve_spans(e, "v1", [spans[1]["span_id"]])[0]["text"] == "不得删除数据。"
    for changed, version in [
        (dict(e, evidence_id="other"), "v1"),
        (dict(e, content=e["content"] + "变化"), "v1"),
        (e, "v2"),
    ]:
        with pytest.raises(DomainError, match="SOURCE_SPAN_INVALID"):
            resolve_spans(changed, version, [spans[1]["span_id"]])


@pytest.mark.parametrize("ids", [[], ["missing"], ["x", "x"]])
def test_missing_empty_and_duplicate_references_fail(ids):
    with pytest.raises(DomainError, match="SOURCE_SPAN_INVALID"):
        resolve_spans(item(), "v1", ids)


def test_table_headers_fences_and_original_step_numbers_remain_in_program_source():
    text = (
        "## 分支\n| 情况 | 不能做 |\n| --- | --- |\n| 无席位 | 自动释放他人许可证 |\n\n"
        "```text\n## 只是代码，不是标题\n\nexample\n```\n7. 不重复刷新。"
    )
    spans = source_spans(item(text), "v1")
    assert len(spans) == 4
    table = spans[1]
    assert "| 情况 | 不能做 |" in table["text"] and "自动释放他人许可证" in table["text"]
    assert table["start_line"] == 2 and table["end_line"] == 4
    assert spans[2]["text"].count("```") == 2
    assert "\n\nexample" in spans[2]["text"]
    assert spans[3]["text"] == "7. 不重复刷新。"
    annotated = annotated_content(item(text), "v1")
    for s in spans:
        assert annotated.count("[" + s["span_id"] + "]") == 1
        assert s["text"] in annotated


def test_model_schema_no_longer_requests_or_accepts_copied_source():
    schema = SupportedStep.model_json_schema()["properties"]
    assert "supporting_quote" not in schema and "source_span_ids" in schema
    with pytest.raises(ValidationError):
        SupportedStep(evidence_id="E", supporting_quote="原文")
    with pytest.raises(ValidationError):
        SupportedStep(evidence_id="E", source_span_ids=[])
    value = SupportedStep(
        evidence_id="E", action="查看设置。", source_span_ids=[source_spans(item(), "v1")[-1]["span_id"]]
    )
    assert "前提：" not in json.dumps(value.model_dump(), ensure_ascii=False)


def test_session_annotations_reuse_and_source_update_reissue_ids():
    from it_helpdesk.session_evidence import SessionEvidence

    cache = SessionEvidence()
    raw = {
        "ok": True,
        "data": {"evidence": [dict(item(), source_kind="manual")], "bridge": {"index_version": "v1"}},
    }
    first = cache.deliver(raw)["data"]["evidence"][0]
    sid = source_spans(item(), "v1")[0]["span_id"]
    assert sid in first["content"]
    assert raw["data"]["evidence"][0]["content"] == item()["content"]
    assert cache.deliver(raw)["data"]["evidence"] == []
    raw["data"]["evidence"][0]["content"] += "新内容"
    changed = cache.deliver(raw)["data"]["evidence"][0]
    assert sid not in changed["content"]
    with pytest.raises(DomainError, match="SOURCE_SPAN_INVALID"):
        resolve_spans(cache.records["E"][1], "v1", [sid])


def test_reviewer_receives_program_resolved_source_not_model_copied_text():
    from it_helpdesk.llm import Answer
    from it_helpdesk.reviewer import review_messages
    from it_helpdesk.session_evidence import SessionEvidence

    e = dict(item(), source_kind="manual")
    e["metadata"] = {"flow_id": "F"}
    cache = SessionEvidence()
    cache.deliver({"ok": True, "data": {"evidence": [e], "bridge": {"index_version": "v1"}}})
    sid = source_spans(e, "v1")[1]["span_id"]
    answer = Answer(
        answer="说明",
        evidence_ids=["E"],
        procedure_flow_ids=["F"],
        steps=[{"evidence_id": "E", "source_span_ids": [sid]}],
    )
    payload = json.loads(review_messages("问题", answer, cache, [], 80000)[-1].content)
    assert "supporting_quote" not in payload["candidate"]["steps"][0]
    assert payload["resolved_support"][0]["source_spans"][0]["text"] == "不得删除数据。"
    assert payload["full_read_evidence"][0]["content"] == e["content"]


def test_multiple_spans_preserve_selected_order_and_repeated_text_has_distinct_ids():
    e = item("步骤。\n步骤。\n条件。")
    spans = source_spans(e, "v1")
    assert spans[0]["span_id"] != spans[1]["span_id"]
    result = resolve_spans(e, "v1", [spans[2]["span_id"], spans[0]["span_id"]])
    assert [s["text"] for s in result] == ["条件。", "步骤。"]
