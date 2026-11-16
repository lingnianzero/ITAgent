import json
import shutil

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
    assert item["metadata"]["fact_ids"] == ["kg-vpn-registration"]
    assert item["is_mock"] is True
    assert item["source"].startswith("synthetic://")
    assert "E102 → 关联组件 → 设备登记服务" in item["content"]
    assert "刷新设备登记" not in item["content"]
    assert item["source"].startswith("synthetic://service-catalog/")
    assert all(e["metadata"]["os"] in {None, "Windows 11"} for e in result["evidence"])
    assert all(e["metadata"]["client_version"] in {None, "2.0"} for e in result["evidence"])


def test_old_version_applicable_but_withdrawn_never_used(knowledge):
    result = knowledge.search("E102", {"os": "Windows 11", "client_version": "1.0"}, limit=10)
    assert any("kg-vpn-legacy-component" in e["metadata"]["fact_ids"] for e in result["evidence"])
    # Fake vector ranks have no semantic meaning: verify applicability before quota truncation.
    from it_helpdesk.retrieval import FilteredVector

    candidates = FilteredVector(knowledge.vector, {"os": "Windows 11", "client_version": "1.0"}).search(
        "E102", limit=len(knowledge.vector.index.records)
    )
    assert any("vpn-e102-win1" in h.record.metadata["fact_ids"] for h in candidates)
    assert all("vpn-obsolete" not in h.record.metadata["fact_ids"] for h in candidates)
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
    monkeypatch.setattr("it_helpdesk.retrieval.source_hashes", lambda: {"graph": "changed"})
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


def test_two_routes_cover_independent_sources_and_fact_sets(knowledge):
    result = knowledge.search("E102", {"os": "Windows 11", "client_version": "2.0"}, limit=10)
    graph = [e for e in result["evidence"] if e["source_kind"] == "graph"]
    corpus = [e for e in result["evidence"] if e["source_kind"] == "manual"]
    assert graph and corpus
    graph_ids = {fid for e in graph for fid in e["metadata"]["fact_ids"]}
    corpus_ids = {fid for e in corpus for fid in e["metadata"]["fact_ids"]}
    assert graph_ids.isdisjoint(corpus_ids)
    assert "kg-vpn-registration" in graph_ids
    assert all(e["metadata"]["source_collection"] == "corpus" for e in corpus)
    assert all(e["metadata"]["source_collection"] == "graph" for e in graph)
    assert all("刷新设备登记" not in e["content"] for e in graph)


def test_graph_only_information_not_copied_into_vector_collection(knowledge):
    records = knowledge.vector.index.records
    assert len(records) == knowledge.manifest["chunk_count"]
    assert len(records) > knowledge.manifest["corpus_count"]
    assert all(r["metadata"]["source_collection"] == "corpus" for r in records)
    assert not any("企业证书服务" in r["content"] for r in records)
    assert "刷新设备登记" not in (knowledge.directory / "graph.tsv").read_text()
    result = knowledge.search("企业证书服务", limit=10)
    graph = [e for e in result["evidence"] if e["source_kind"] == "graph"]
    assert {"kg-vpn-registration-dependency", "kg-vpn-impact"} <= {
        fid for e in graph for fid in e["metadata"]["fact_ids"]
    }


def test_two_hop_path_keeps_both_edges_and_filters_all_conditions(knowledge):
    plan = {
        "schema_version": "3.0",
        "question": "E102",
        "entities": [
            {"mention": "E102", "canonical_name": "E102", "entity_type": "ERROR_CODE", "confidence": 1.0}
        ],
        "intent": "dependencies",
        "graph_query": {"max_hops": 2, "direction": "outgoing"},
    }
    result = knowledge.search("E102", {"os": "Windows 11", "client_version": "2.0"}, limit=10, plan=plan)
    graph = [e for e in result["evidence"] if e["source_kind"] == "graph"]
    path = next(e for e in graph if e["metadata"]["retrieval_hops"] == 2)
    assert path["metadata"]["fact_ids"] == ["kg-vpn-registration", "kg-vpn-registration-dependency"]
    assert "设备登记服务 → 依赖 → 企业证书服务" in path["content"]
    assert len(path["metadata"]["path_relations"]) == 2
    wrong = knowledge.search("E102", {"os": "macOS", "client_version": "2.0"}, limit=10, plan=plan)
    assert not any("kg-vpn-registration-dependency" in e["metadata"]["fact_ids"] for e in wrong["evidence"])


@pytest.mark.parametrize("collection", ["corpus", "graph", "domain"])
def test_each_input_change_invalidates_index(knowledge, monkeypatch, tmp_path, collection):
    from it_helpdesk.retrieval import source_paths

    original = source_paths()
    changed = tmp_path / "changed-source"
    if original[collection].is_dir():
        shutil.copytree(original[collection], changed)
        file = next(changed.glob("*.md"))
        file.write_text(file.read_text() + "\n")
    else:
        changed.write_bytes(original[collection].read_bytes() + b"\n")
    paths = {**original, collection: changed}
    monkeypatch.setattr("it_helpdesk.retrieval.source_paths", lambda: paths)
    with pytest.raises(ValueError, match="Source changed"):
        knowledge.search("E102")
    with pytest.raises(ValueError, match="incompatible"):
        KnowledgeService(knowledge.settings)


def test_old_index_schema_requires_explicit_rebuild(knowledge):
    path = knowledge.directory / "it-manifest.json"
    manifest = json.loads(path.read_text())
    manifest.pop("build_schema")
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="incompatible"):
        KnowledgeService(knowledge.settings)


def test_editing_corpus_does_not_change_graph_and_reverse(settings, monkeypatch, tmp_path):
    from it_helpdesk.retrieval import source_paths

    paths = source_paths()
    build_index(settings)
    first = KnowledgeService(settings)
    original_graph = (first.directory / "graph.tsv").read_bytes()
    corpus = tmp_path / "manuals"
    shutil.copytree(paths["corpus"], corpus)
    for file in corpus.glob("*.md"):
        file.write_text(file.read_text().replace("刷新设备登记", "演示替代步骤"))
    monkeypatch.setattr("it_helpdesk.retrieval.source_paths", lambda: {**paths, "corpus": corpus})
    build_index(settings)
    second = KnowledgeService(settings)
    assert (second.directory / "graph.tsv").read_bytes() == original_graph
    original_chunks = (second.directory / "chunks.jsonl").read_bytes()
    graph = tmp_path / "relations.jsonl"
    graph.write_text(paths["graph"].read_text().replace("企业证书服务", "备用证书服务"))
    monkeypatch.setattr(
        "it_helpdesk.retrieval.source_paths", lambda: {**paths, "corpus": corpus, "graph": graph}
    )
    build_index(settings)
    third = KnowledgeService(settings)
    assert (third.directory / "chunks.jsonl").read_bytes() == original_chunks
    assert (third.directory / "graph.tsv").read_bytes() != original_graph


def test_same_query_can_retrieve_complementary_manual_and_topology(knowledge):
    # Exact text is deterministic even with Fake Encoder; this tests routing, not semantic quality.
    manual = next(r for r in knowledge.vector.index.records if r["id"] == "manual:vpn-e102-win2")
    result = knowledge.search(
        manual["retrieval_text"], {"os": "Windows 11", "client_version": "2.0"}, limit=10
    )
    assert any(e["source_kind"] == "manual" and "刷新设备登记" in e["content"] for e in result["evidence"])
    assert any(e["source_kind"] == "graph" and "设备登记服务" in e["content"] for e in result["evidence"])


def test_no_graph_match_does_not_disable_corpus_search(knowledge):
    result = knowledge.search("一个未录入的实体 XYZ123", limit=10)
    assert result["evidence"]
    assert all(e["source_kind"] == "manual" for e in result["evidence"])


def test_invalid_independent_graph_source_cannot_replace_index(settings, knowledge, monkeypatch, tmp_path):
    from it_helpdesk.retrieval import source_paths

    paths = source_paths()
    graph = tmp_path / "duplicate.jsonl"
    graph.write_bytes(paths["graph"].read_bytes() + paths["graph"].read_bytes())
    monkeypatch.setattr("it_helpdesk.retrieval.source_paths", lambda: {**paths, "graph": graph})
    before = (settings.app_data_dir / "current-index.json").read_bytes()
    with pytest.raises(ValueError, match="unique fact_id"):
        build_index(settings)
    assert (settings.app_data_dir / "current-index.json").read_bytes() == before


def test_search_profile_encodes_queries_but_returns_complete_manual(knowledge):
    import hashlib

    import numpy as np
    from embedding_encoder import FakeEmbeddingEncoder

    records = knowledge.vector.index.records
    assert all(r["retrieval_text"] != r["content"] for r in records)
    manual = next(r for r in records if r["id"] == "manual:vpn-e102-win2")
    assert "手册规定哪些条件、步骤和结果分支" in manual["retrieval_text"]
    assert "1. 在客户端关于页面" not in manual["retrieval_text"]
    assert "### 操作步骤" in manual["content"]
    assert "### 失败后的处理" in manual["content"]
    assert "不得关闭证书校验" in manual["content"]
    for text in (manual["retrieval_text"], manual["content"]):
        assert "Windows 11" in text and "2.0" in text and "E102" in text
    assert "search" not in manual["metadata"]
    assert manual["payload"]["search"]["questions"]
    assert (
        manual["metadata"]["retrieval_text_hash"]
        == hashlib.sha256(manual["retrieval_text"].encode()).hexdigest()
    )
    # Exercise the real Adapt build/load: stored vectors must encode retrieval_text, not content.
    expected = FakeEmbeddingEncoder().encode_documents([r["retrieval_text"] for r in records])
    np.testing.assert_allclose(knowledge.vector.index.vectors, expected, atol=1e-6)
    hits = knowledge.vector.search(manual["retrieval_text"], limit=1)
    assert hits[0].record.id == manual["id"]
    result = knowledge.search(manual["retrieval_text"], limit=10)
    evidence = next(e for e in result["evidence"] if e["evidence_id"] == manual["id"])
    assert evidence["content"] == manual["content"]
    assert "常见提问：" not in result["context"]


def test_search_only_edit_changes_vector_input_but_preserves_answer_content(settings, tmp_path):
    import copy

    from it_helpdesk.retrieval import compile_corpus, read_source, source_paths

    original = read_source(source_paths()["corpus"])
    changed = copy.deepcopy(original)
    changed[0]["sections"][0]["search"]["questions"].append("设备换新后为什么无法拨入？")
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    compile_corpus(original, a)
    compile_corpus(changed, b)
    first = json.loads((a / "chunks.jsonl").read_text().splitlines()[0])
    second = json.loads((b / "chunks.jsonl").read_text().splitlines()[0])
    assert first["content"] == second["content"]
    assert first["metadata"]["content_hash"] == second["metadata"]["content_hash"]
    assert first["retrieval_text"] != second["retrieval_text"]
    assert first["metadata"]["retrieval_text_hash"] != second["metadata"]["retrieval_text_hash"]


@pytest.mark.parametrize(
    "search",
    [
        None,
        {},
        {"summary": "x", "questions": [], "keywords": ["x"]},
        {"summary": "x", "questions": ["x"], "keywords": "not-a-list"},
        {"summary": " ", "questions": ["x"], "keywords": ["x"]},
    ],
)
def test_invalid_search_profile_cannot_publish(settings, knowledge, monkeypatch, tmp_path, search):
    from it_helpdesk.retrieval import source_paths

    paths = source_paths()
    from it_helpdesk.retrieval import read_source

    records = read_source(paths["corpus"])
    records[0]["sections"][0]["search"] = search
    source = tmp_path / "invalid-manuals.jsonl"
    source.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records))
    monkeypatch.setattr("it_helpdesk.retrieval.source_paths", lambda: {**paths, "corpus": source})
    pointer = (settings.app_data_dir / "current-index.json").read_bytes()
    with pytest.raises(ValueError, match="search"):
        build_index(settings)
    assert (settings.app_data_dir / "current-index.json").read_bytes() == pointer


def test_old_corpus_template_requires_rebuild(knowledge):
    path = knowledge.directory / "it-manifest.json"
    manifest = json.loads(path.read_text())
    manifest.pop("corpus_template_version")
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="incompatible"):
        KnowledgeService(knowledge.settings)
