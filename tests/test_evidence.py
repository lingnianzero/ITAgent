import copy

import pytest

from it_helpdesk.evidence import CONTEXT_HEADER, ExpansionPolicy, assemble_evidence
from it_helpdesk.ingestion import manual_records
from it_helpdesk.retrieval import KnowledgeService, build_index, read_source, source_paths


def records_for(name="handbook-vpn"):
    doc = next(d for d in read_source(source_paths()["corpus"]) if d["fact_id"] == name)
    return doc, [r.__dict__ for r in manual_records(doc, source_line=1)]


def candidate(record):
    return {
        "evidence_id": record["id"],
        "content": record["content"],
        "source_kind": "manual",
        "source": record["source"],
        "score": 1.0,
        "rank": 1,
        "is_mock": True,
        "is_verified": None,
        "metadata": {**record["metadata"], "retrieval_route": "vector", "source_rank": 1},
    }


def win_records():
    _, records = records_for()
    unit = [r for r in records if r["metadata"]["section_id"] == "win2-registration"]
    return records, unit


def test_single_hit_expands_complete_unit_in_original_order_and_actual_citations():
    records, unit = win_records()
    originals = copy.deepcopy(records)
    seed = candidate(unit[1])  # Only the action-step block is initially retrieved.
    selected, context, flows, warnings = assemble_evidence([seed], records, {}, limit=10, max_chars=10000)
    assert [e["evidence_id"] for e in selected] == [r["id"] for r in unit]
    assert flows[0]["complete"] and not flows[0]["missing_evidence_ids"]
    assert "已补齐声明范围" in context
    for text in ("现场确认", "登记与连接", "结果分支表", "升级前复核", "不得关闭证书校验"):
        assert text in context
    assert len(selected) == 6 and len(context) <= 10000
    assert not warnings
    assert all(e["metadata"]["flow_status"] == "complete" for e in selected)
    assert all(e["evidence_id"] in {r["id"] for r in records} for e in selected)
    additions = [e for e in selected if e["evidence_id"] != seed["evidence_id"]]
    assert all(
        e["score"] is None and e["metadata"]["expanded_from"] == seed["evidence_id"] for e in additions
    )
    assert records == originals  # Query annotations must not mutate the index.
    assert "flow_status" not in seed["metadata"]


def test_multiple_hits_in_same_flow_are_not_expanded_twice():
    records, unit = win_records()
    selected, _, flows, _ = assemble_evidence(
        [candidate(r) for r in unit], records, {}, limit=10, max_chars=10000
    )
    assert len(flows) == 1 and flows[0]["complete"]
    assert len(selected) == len({e["evidence_id"] for e in selected}) == len(unit)


@pytest.mark.parametrize(
    "limit,max_chars,policy,reason",
    [
        (2, 10000, ExpansionPolicy(), "evidence_limit"),
        (10, 10000, ExpansionPolicy(max_flow_chunks=2), "flow_chunk_budget"),
        (10, 10000, ExpansionPolicy(max_flow_chars=2300), "flow_char_budget"),
        (10, 2300, ExpansionPolicy(), "context_budget_exhausted"),
    ],
)
def test_partial_flow_keeps_hit_and_discloses_missing_blocks(limit, max_chars, policy, reason):
    records, unit = win_records()
    seed = candidate(unit[1])
    selected, context, flows, warnings = assemble_evidence(
        [seed], records, {}, limit=limit, max_chars=max_chars, policy=policy
    )
    assert selected and seed["evidence_id"] in {e["evidence_id"] for e in selected}
    assert not flows[0]["complete"] and flows[0]["missing_evidence_ids"]
    assert reason in flows[0]["reasons"]
    assert "incomplete_business_flow" in warnings
    assert "资料不完整" in context and "不能作为完整操作流程" in context
    assert len(selected) <= limit and len(context) <= max_chars
    originals = {r["id"]: r["content"] for r in unit}
    assert all(e["content"] == originals[e["evidence_id"]] for e in selected)  # Never slice steps to fit.


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "withdrawn"),
        ("os", "macOS"),
        ("client_version", "1.0"),
        ("parent_id", "another-doc"),
        ("flow_id", "another-flow"),
        ("product", "account"),
    ],
)
def test_supplemented_member_must_match_scope_ownership_and_status(field, value):
    records, unit = win_records()
    seed = candidate(unit[0])
    unit[1]["metadata"][field] = value
    selected, _, flows, _ = assemble_evidence([seed], records, {}, limit=10, max_chars=10000)
    assert unit[1]["id"] not in {e["evidence_id"] for e in selected}
    assert not flows[0]["complete"]
    assert flows[0]["unavailable"][unit[1]["id"]] == "scope_or_status_mismatch"


def test_missing_source_member_is_not_silently_considered_complete():
    records, unit = win_records()
    seed = candidate(unit[0])
    records = [r for r in records if r["id"] != unit[1]["id"]]
    _, _, flows, warnings = assemble_evidence([seed], records, {}, limit=10, max_chars=10000)
    assert not flows[0]["complete"]
    assert unit[1]["id"] in flows[0]["missing_evidence_ids"]
    assert "missing_source_chunk" in warnings


def test_tiny_context_returns_no_unbudgeted_evidence_but_reports_gap():
    records, unit = win_records()
    selected, context, flows, warnings = assemble_evidence(
        [candidate(unit[0])], records, {}, limit=10, max_chars=100
    )
    assert selected == [] and context == CONTEXT_HEADER
    assert not flows[0]["complete"] and "context_budget_exhausted" in warnings


def test_cross_section_flow_uses_explicit_order_not_related_sections_or_entire_parent():
    doc, _ = records_for("handbook-account")
    doc["sections"] = doc["sections"][:2]
    # Internal grouping compatibility; real source grouping is now inferred from H2, never authored flows.
    doc["parser_version"] = None
    doc["flows"] = [
        {
            "flow_id": "test-combined",
            "title": "测试同范围分组",
            "section_ids": [s["section_id"] for s in doc["sections"]],
        }
    ]
    records = [r.__dict__ for r in manual_records(doc, source_line=1)]
    seed = candidate(records[1])
    selected, _, flows, _ = assemble_evidence([seed], records, {}, limit=10, max_chars=10000)
    assert flows[0]["complete"]
    assert [e["metadata"]["section_id"] for e in selected] == doc["flows"][0]["section_ids"]
    assert all(e["metadata"]["flow_grouping"] == "explicit" for e in selected)
    records, unit = win_records()
    selected, _, _, _ = assemble_evidence([candidate(unit[0])], records, {}, limit=10, max_chars=10000)
    assert all(e["metadata"]["section_id"] == "win2-registration" for e in selected)
    assert all("macOS 钥匙串访问提示" not in e["content"] for e in selected)


@pytest.mark.parametrize(
    "mutation", ["mix", "duplicate-id", "duplicate-member", "missing-section", "collision"]
)
def test_invalid_flow_declarations_rejected(mutation):
    doc, _ = records_for()
    if mutation == "mix":
        doc["flows"] = [
            {"flow_id": "bad", "title": "错误混合", "section_ids": ["win2-registration", "mac-certificate"]}
        ]
    elif mutation == "duplicate-id":
        doc["flows"].append(copy.deepcopy(doc["flows"][0]))
    elif mutation == "duplicate-member":
        doc["flows"][0]["section_ids"].append("win2-registration")
    elif mutation == "missing-section":
        doc["flows"][0]["section_ids"] = ["missing"]
    else:
        doc["flows"] = [{"flow_id": "mac-certificate", "title": "冲突", "section_ids": ["win2-registration"]}]
    with pytest.raises(ValueError):
        manual_records(doc, source_line=1)


def test_real_search_returns_hits_then_explicit_read_keeps_order_and_diagnostics(settings):
    build_index(settings)
    knowledge = KnowledgeService(settings)
    seed = next(
        r
        for r in knowledge.vector.index.records
        if r["metadata"].get("section_id") == "win2-registration" and "登记与连接" in r["metadata"]["section"]
    )
    filters = {"os": "Windows 11", "client_version": "2.0"}
    result = knowledge.search(seed["retrieval_text"], filters, limit=2)
    assert len(result["evidence"]) <= 2
    assert result["diagnostics"]["flow_read"]["automatic"] is False
    assert not any(e["metadata"].get("retrieval_method") == "flow_expansion" for e in result["evidence"])
    entry = next(e for e in result["flow_entries"] if e["flow_id"] == seed["metadata"]["flow_id"])
    full = knowledge.get_business_flow(entry["flow_id"], entry["index_version"], filters)
    flow = full["flows"][0]
    assert flow["complete"]
    assert [e["evidence_id"] for e in full["evidence"]] == flow["expected_evidence_ids"]
    assert len(full["evidence"]) == 6
    assert len(full["evidence"]) == len({e["evidence_id"] for e in full["evidence"]})
    assert "已补齐声明范围" in full["context"]
    assert result["diagnostics"]["total"]["adopted_count"] == len(result["evidence"])


def test_short_faq_is_single_complete_unit_and_graph_not_treated_as_flow():
    doc = read_source(source_paths()["corpus"])[0]
    records = [r.__dict__ for r in manual_records(doc, source_line=1)]
    graph = {
        "evidence_id": "kg-test",
        "source_kind": "graph",
        "source": "synthetic://test",
        "content": "组件A → 依赖 → 组件B",
        "metadata": {"retrieval_route": "graph"},
    }
    selected, _, flows, _ = assemble_evidence(
        [graph, candidate(records[0])], records, {}, limit=2, max_chars=10000
    )
    assert len(selected) == 2 and len(flows) == 1 and flows[0]["complete"]
    assert "flow_status" not in selected[0]["metadata"]


def test_expansion_obeys_user_filter_even_if_seed_candidate_slips_through():
    records, unit = win_records()
    selected, _, flows, warnings = assemble_evidence(
        [candidate(unit[0])], records, {"os": "macOS"}, limit=10, max_chars=10000
    )
    assert selected == [] and not flows[0]["complete"]
    assert "scope_or_status_mismatch" in warnings


def test_unavailable_unit_does_not_hide_next_available_candidate():
    records, unit = win_records()
    short = next(r for r in records if r["metadata"]["section_id"] == "legacy-config")
    seed = candidate(unit[0])
    for r in unit:
        r["metadata"]["status"] = "withdrawn"
    selected, _, flows, _ = assemble_evidence(
        [seed, candidate(short)], records, {}, limit=10, max_chars=10000
    )
    assert [e["evidence_id"] for e in selected] == [short["id"]]
    assert not flows[0]["complete"] and flows[1]["complete"]


async def test_fake_answer_exposes_partial_flow_warning(settings):
    from it_helpdesk.llm import ask

    class Tools:
        async def call(self, name, args):
            return {
                "ok": True,
                "data": {
                    "evidence": [{"evidence_id": "actual-chunk", "content": "局部步骤"}],
                    "context": "资料不完整，不能作为完整操作流程。局部步骤",
                    "flows": [{"complete": False}],
                    "warnings": ["incomplete_business_flow"],
                },
            }

    result = await ask(settings, Tools(), "问题", backend="fake")
    assert "资料不完整" in result["answer"]
    assert result["warnings"] == ["incomplete_business_flow"]
    assert not result["flows"][0]["complete"]
