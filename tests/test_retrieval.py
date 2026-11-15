import json

import pytest

from it_helpdesk.retrieval import KnowledgeService, build_index


@pytest.fixture
def knowledge(settings):
    build_index(settings)
    return KnowledgeService(settings)


def test_graph_facts_keep_source_version_mock_and_condition(knowledge):
    result = knowledge.search("E102", {"os": "Windows 11", "client_version": "2.0"}, limit=10)
    graphs = [e for e in result["evidence"] if e["source_kind"] == "graph"]
    assert len(graphs) == 1
    item = graphs[0]
    assert item["metadata"]["fact_ids"] == ["vpn-e102-win2"]
    assert item["is_mock"] is True
    assert item["source"].startswith("synthetic://")
    assert "刷新设备登记" in item["content"]
    assert all(e["metadata"]["os"] in {None, "Windows 11"} for e in result["evidence"])
    assert all(e["metadata"]["client_version"] in {None, "2.0"} for e in result["evidence"])


def test_old_version_applicable_but_withdrawn_never_used(knowledge):
    result = knowledge.search("E102", {"os": "Windows 11", "client_version": "1.0"}, limit=10)
    assert any("vpn-e102-win1" in e["metadata"]["fact_ids"] for e in result["evidence"])
    assert not any("vpn-obsolete" in e["metadata"]["fact_ids"] for e in result["evidence"])


def test_code_case_preserves_original_query(knowledge):
    result = knowledge.search("e102", {"os": "Windows 11", "client_version": "2.0"})
    assert result["query_plan"]["question"] == "e102"
    assert any(e["source_kind"] == "graph" for e in result["evidence"])


def test_invalid_plan_explicit_vector_fallback(knowledge):
    result = knowledge.search("E102", plan={"schema_version": "wrong"})
    assert result["bridge"]["warning"] == "invalid_plan_vector_only_fallback"
    assert not any(e["source_kind"] == "graph" for e in result["evidence"])
    assert result["evidence"]


def test_bad_filters_are_rejected(knowledge):
    with pytest.raises(ValueError):
        knowledge.search("E102", {"user_id": "bob"})


def test_backend_and_source_mismatch_require_rebuild(settings, knowledge, monkeypatch):
    settings.embedding_backend = "bge-cpu"
    with pytest.raises(ValueError, match="incompatible"):
        KnowledgeService(settings)
    monkeypatch.setattr("it_helpdesk.retrieval.source_hash", lambda: "changed")
    with pytest.raises(ValueError, match="Source changed"):
        knowledge.search("E102")


def test_failed_build_does_not_replace_published_index(settings, knowledge, monkeypatch):
    before = (settings.app_data_dir / "current-index.json").read_text()

    def fail(*args, **kwargs):
        raise RuntimeError("injected build error")

    monkeypatch.setattr("it_helpdesk.retrieval.build_knowledge_index", fail)
    with pytest.raises(RuntimeError):
        build_index(settings)
    assert (settings.app_data_dir / "current-index.json").read_text() == before
    assert json.loads(before)["directory"] == knowledge.directory.name


def test_context_only_contains_final_evidence_after_limits(knowledge):
    result = knowledge.search("E102", {"os": "Windows 11", "client_version": "2.0"}, limit=1)
    assert len(result["evidence"]) == 1
    assert result["evidence"][0]["evidence_id"] in result["context"]
    assert "macOS" not in result["context"]
    assert "适用条件" in result["context"]
