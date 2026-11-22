import copy
import json
from contextlib import asynccontextmanager

import pytest
from langchain_core.messages import AIMessage

from it_helpdesk import llm
from it_helpdesk.business_flows import BusinessFlowReader
from it_helpdesk.contracts import DomainError
from it_helpdesk.mcp_client import MCPTools
from it_helpdesk.retrieval import KnowledgeService, build_index
from it_helpdesk.session_evidence import SessionEvidence
from it_helpdesk.source_spans import source_spans


@pytest.fixture
def knowledge(settings):
    build_index(settings)
    return KnowledgeService(settings)


def assert_error(code, fn):
    with pytest.raises(DomainError) as exc:
        fn()
    assert exc.value.code == code


def test_search_does_not_fetch_siblings_and_exposes_versioned_flow_entry(knowledge):
    record = next(
        r
        for r in knowledge.vector.index.records
        if r["metadata"]["flow_id"] == "handbook-vpn:win2-registration"
    )
    result = knowledge.search(
        record["retrieval_text"],
        {"os": "Windows 11", "client_version": "2.0"},
        1,
        plan={
            "schema_version": "3.0",
            "question": record["retrieval_text"],
            "entities": [],
            "intent": "test",
            "graph_query": {},
            "semantic_query": "",
        },
    )
    assert len(result["evidence"]) == 1
    assert result["evidence"][0]["evidence_id"] == record["id"]
    assert result["flow_entries"][0]["flow_id"] == "handbook-vpn:win2-registration"
    assert result["flow_entries"][0]["member_count"] == 6
    assert result["flow_entries"][0]["read_tool"] == "get_business_flow"
    assert result["flows"][0]["reasons"] == ["search_hits_only"]
    assert not result["flows"][0]["complete"]
    assert "flow_expansion" not in result["diagnostics"]


@pytest.mark.parametrize(
    "flow_id",
    ["handbook-software:license", "handbook-vpn:win2-registration", "handbook-vpn:network-diagnostics"],
)
def test_direct_read_gets_all_members_without_encoding_query(knowledge, monkeypatch, flow_id):
    def forbidden(*args, **kwargs):
        pytest.fail("flow reading must not encode or retrieve")

    monkeypatch.setattr(knowledge.vector, "search", forbidden)
    result = knowledge.get_business_flow(flow_id, knowledge.directory.name)
    expected = knowledge.flow_reader().units[flow_id]["evidence_ids"]
    assert result["operation"] == "flow_read"
    assert result["flows"][0]["complete"]
    assert [e["evidence_id"] for e in result["evidence"]] == expected
    assert all(
        e["score"] is None and e["metadata"]["retrieval_method"] == "flow_read" for e in result["evidence"]
    )


def test_complete_read_more_than_twelve_members_and_explicit_response_size_failure(knowledge):
    reader = knowledge.flow_reader()
    template = next(iter(reader.records.values()))
    records = []
    ids = [f"part-{i}" for i in range(15)]
    for i, eid in enumerate(ids):
        r = copy.deepcopy(template)
        r["id"] = eid
        r["content"] = f"步骤{i + 1}：只读核对。"
        r["metadata"].update(
            flow_id="large",
            flow_evidence_ids=ids,
            parent_id="manual",
            section_id="section",
            os=None,
            client_version=None,
            status="active",
        )
        r["metadata"]["text"] = r["content"]
        records.append(r)
    unit = {
        "flow_id": "large",
        "title": "十五步骤",
        "evidence_ids": ids,
        "scope": {k: records[0]["metadata"][k] for k in ("product", "os", "client_version", "status")},
        "parent_id": "manual",
        "section_ids": ["section"],
    }
    large = BusinessFlowReader(records, [unit], "snapshot", 500000)
    result = large.read("large", "snapshot")
    assert len(result["evidence"]) == 15 and result["flows"][0]["complete"]
    size = len(json.dumps(result, ensure_ascii=False))
    # The response advertises its limit, so solve the size field before checking the exact boundary.
    for _ in range(3):
        result["flow_entries"][0]["max_response_chars"] = size
        size = len(json.dumps(result, ensure_ascii=False))
    large.max_response_chars = size
    assert len(large.read("large", "snapshot")["evidence"]) == 15
    large.max_response_chars = size - 1
    assert_error("FLOW_TOO_LARGE", lambda: large.read("large", "snapshot"))


def test_read_rejects_wrong_snapshot_scope_missing_withdrawn_and_invalid_membership(knowledge):
    version = knowledge.directory.name
    fid = "handbook-vpn:win2-registration"
    assert_error("INDEX_VERSION_MISMATCH", lambda: knowledge.get_business_flow(fid, "other"))
    assert_error("FLOW_NOT_FOUND", lambda: knowledge.get_business_flow("other", version))
    assert_error(
        "FLOW_SCOPE_OR_STATUS_MISMATCH", lambda: knowledge.get_business_flow(fid, version, {"os": "macOS"})
    )
    assert_error(
        "FLOW_SCOPE_OR_STATUS_MISMATCH",
        lambda: knowledge.get_business_flow(fid, version, {"client_version": "1.0"}),
    )
    assert_error(
        "FLOW_SCOPE_OR_STATUS_MISMATCH",
        lambda: knowledge.get_business_flow(fid, version, {"product": "account"}),
    )
    reader = knowledge.flow_reader()
    eid = reader.units[fid]["evidence_ids"][1]
    saved = reader.records.pop(eid)
    assert_error("FLOW_INCOMPLETE", lambda: reader.read(fid, version))
    reader.records[eid] = copy.deepcopy(saved)
    reader.records[eid]["metadata"]["status"] = "withdrawn"
    assert_error("FLOW_SCOPE_OR_STATUS_MISMATCH", lambda: reader.read(fid, version))
    reader.records[eid] = copy.deepcopy(saved)
    reader.records[eid]["metadata"]["flow_evidence_ids"] = [eid]
    assert_error("FLOW_MEMBERSHIP_INVALID", lambda: reader.read(fid, version))


def test_read_rejects_changed_source_and_does_not_mutate_records(knowledge, monkeypatch):
    from it_helpdesk import retrieval

    before = copy.deepcopy(knowledge.vector.index.records)
    knowledge.get_business_flow("handbook-software:license", knowledge.directory.name)
    assert knowledge.vector.index.records == before
    monkeypatch.setattr(retrieval, "source_hashes", lambda: {})
    assert_error(
        "SOURCE_CHANGED",
        lambda: knowledge.get_business_flow("handbook-software:license", knowledge.directory.name),
    )


def test_search_history_is_not_full_read_proof_and_repeated_full_read_is_deduplicated(knowledge):
    cache = SessionEvidence()
    fid = "handbook-vpn:win2-registration"
    full = knowledge.get_business_flow(fid, knowledge.directory.name, {"os": "Windows 11"})
    search = copy.deepcopy(full)
    search["operation"] = "search"
    cache.deliver({"ok": True, "data": search})
    assert not cache.has_complete_read(fid)
    assert cache.required_reads([full["evidence"][0]["evidence_id"]], [fid]) == [fid]
    args = cache.read_arguments({"flow_id": fid, "index_version": knowledge.directory.name})
    assert args["filters"] == {"os": "Windows 11"}
    assert_error("FLOW_FILTERS_CHANGED", lambda: cache.read_arguments({**args, "filters": {"os": "macOS"}}))
    assert_error(
        "FLOW_NOT_DISCOVERED", lambda: cache.read_arguments({"flow_id": fid, "index_version": "stale"})
    )
    result = cache.deliver({"ok": True, "data": full})["data"]
    assert result["evidence"] == [] and len(result["reused_evidence_ids"]) == 6
    assert cache.has_complete_read(fid)
    assert result["session_flows"][0]["full_read_verified"]
    assert cache.required_reads([full["evidence"][0]["evidence_id"]], [fid]) == []
    changed = copy.deepcopy(full)
    changed["operation"] = "search"
    changed["evidence"][0]["content"] += "changed"
    cache.deliver({"ok": True, "data": changed})
    assert not cache.has_complete_read(fid)
    cache.reset()
    assert not cache.has_complete_read(fid)


async def test_real_mcp_flow_tool_discovery_and_errors(settings):
    build_index(settings)
    async with MCPTools(settings, "alice") as tools:
        assert "get_business_flow" in tools.schemas
        schemas = [t["function"]["name"] for t in tools.model_tools()]
        assert "get_business_flow" in schemas and "create_ticket" not in schemas
        search = await tools.call("search_knowledge", {"query": "E102 Windows 11", "limit": 1})
        assert search["ok"] and len(search["data"]["evidence"]) <= 1
        version = search["data"]["bridge"]["index_version"]
        result = await tools.call(
            "get_business_flow",
            {
                "flow_id": "handbook-vpn:win2-registration",
                "index_version": version,
                "filters": {"os": "Windows 11", "client_version": "2.0"},
            },
        )
        assert result["ok"] and len(result["data"]["evidence"]) == 6
        assert result["data"]["flows"][0]["complete"]
        failure = await tools.call(
            "get_business_flow", {"flow_id": "handbook-vpn:win2-registration", "index_version": "stale"}
        )
        assert not failure["ok"] and failure["error_code"] == "INDEX_VERSION_MISMATCH"


async def test_procedure_submission_requires_read_then_allows_final_answer(settings, knowledge, monkeypatch):
    fid = "handbook-vpn:win2-registration"
    full = knowledge.get_business_flow(fid, knowledge.directory.name)
    search = copy.deepcopy(full)
    search["operation"] = "search"
    search["evidence"] = full["evidence"][:1]
    expected = full["flows"][0]["expected_evidence_ids"]
    search["flows"][0].update(
        included_evidence_ids=expected[:1],
        missing_evidence_ids=expected[1:],
        complete=False,
        reasons=["search_hits_only"],
    )
    count = 0
    errors = []

    class Model:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            nonlocal count
            count += 1
            if count == 1:
                name, args = "search_knowledge", {"query": "E102"}
            elif count == 3:
                errors.append(json.loads(messages[-1].content)["error_code"])
                name, args = "get_business_flow", {"flow_id": fid, "index_version": knowledge.directory.name}
            else:
                name, args = (
                    "submit_answer",
                    {
                        "answer": "按资料顺序执行。",
                        "answer_kind": "procedure",
                        "procedure_flow_ids": [fid],
                        "knowledge_conclusion": {"status": "evidence_available"},
                        "steps": [
                            {
                                "evidence_id": expected[0],
                                "source_span_ids": [
                                    source_spans(full["evidence"][0], knowledge.directory.name)[0]["span_id"]
                                ],
                            }
                        ],
                        "evidence_ids": expected[:1],
                    },
                )
            return AIMessage(content="", tool_calls=[{"id": str(count), "name": name, "args": args}])

    @asynccontextmanager
    async def provider(_):
        yield Model()

    monkeypatch.setattr(llm, "provider", provider)

    class Tools:
        schemas = {"search_knowledge": {}, "get_business_flow": {}}

        def model_tools(self):
            return []

        async def call(self, name, args):
            return {"ok": True, "data": search if name == "search_knowledge" else full}

    result = await llm.ask(settings, Tools(), "给出完整流程", backend="live", max_calls=4)
    assert errors == ["FLOW_READ_REQUIRED"]
    assert result["answer_kind"] == "procedure"
    assert result["retrieval_delivery"]["flow_read_calls"] == 1
    assert result["retrieval_delivery"]["repeated_evidence"] == 1


def test_incomplete_read_response_cannot_create_full_read_proof(knowledge):
    fid = "handbook-vpn:win2-registration"
    full = knowledge.get_business_flow(fid, knowledge.directory.name)
    broken = copy.deepcopy(full)
    broken["evidence"] = broken["evidence"][:1]
    cache = SessionEvidence()
    cached = copy.deepcopy(full)
    cached["operation"] = "search"
    cache.deliver({"ok": True, "data": cached})
    cache.deliver({"ok": True, "data": broken})
    assert not cache.has_complete_read(fid)
    assert cache.required_reads([], [fid]) == [fid]


def test_flow_read_cli_reports_stale_version_without_returning_partial_content(settings, monkeypatch):
    from typer.testing import CliRunner

    from it_helpdesk.cli import app

    build_index(settings)
    monkeypatch.setenv("APP_DATA_DIR", str(settings.app_data_dir))
    monkeypatch.setenv("EMBEDDING_BACKEND", "fake")
    result = CliRunner().invoke(app, ["flow-read", "handbook-software:license", "stale"])
    assert result.exit_code == 1
    value = json.loads(result.output)
    assert value == {"ok": False, "error_code": "INDEX_VERSION_MISMATCH"}
