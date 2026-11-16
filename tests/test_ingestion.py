import copy
import json

import pytest

from it_helpdesk.ingestion import ChunkPolicy, manual_records, split_markdown
from it_helpdesk.retrieval import KnowledgeService, build_index, read_source, source_paths


def long_manual():
    return next(r for r in read_source(source_paths()["corpus"]) if r["fact_id"] == "handbook-vpn")


def test_long_manual_children_keep_scope_safety_and_section_search():
    doc = long_manual()
    records = manual_records(doc, source_line=13)
    assert len(records) > len(doc["sections"])
    win = [r for r in records if r.metadata["section_id"] == "win2-registration"]
    assert len(win) > 1
    assert len({r.retrieval_text for r in win}) == len(win)
    assert all(r.metadata["parent_id"] == doc["source_id"] for r in records)
    for record in win:
        assert record.metadata["os"] == "Windows 11"
        assert record.metadata["client_version"] == "2.0"
        assert "13-handbook-vpn.md:" in record.metadata["source_location"]
        assert record.metadata["source_lines"][0] >= 1
        assert record.metadata["section_lines"][0] <= record.metadata["section_lines"][1]
        assert "不得关闭证书校验" in record.content
        assert "仅适用于 Windows 11" in record.content
        assert "分段提示" in record.content
        assert record.metadata["fact_ids"] == ["handbook-vpn-win2-registration"]
        assert "sections" not in record.payload
        assert "macOS 钥匙串访问提示" not in record.content
        assert record.metadata["flow_grouping"] == "heading_hierarchy"
    assert win[0].metadata["previous_chunk_id"] is None
    assert win[-1].metadata["next_chunk_id"] is None
    assert win[1].metadata["previous_chunk_id"] == win[0].metadata["chunk_id"]
    assert win[0].metadata["next_chunk_id"] == win[1].metadata["chunk_id"]


def test_markdown_source_is_preserved_without_splitting_steps_tables_or_fences():
    doc = long_manual()
    section = doc["sections"][0]
    records = [
        r for r in manual_records(doc, source_line=1) if r.metadata["section_id"] == section["section_id"]
    ]
    source_lines = section["text"].splitlines()
    covered = set()
    for record in records:
        start, end = record.metadata["section_lines"]
        assert record.metadata["text"] == "\n".join(source_lines[start - 1 : end])
        covered.update(range(start - 1, end))
    # ATX headings are separately retained in heading_path/content. All other nonempty lines survive.
    assert all(
        i in covered for i, line in enumerate(source_lines) if line.strip() and not line.startswith("#")
    )
    table = [r for r in records if "| 观察结果 |" in r.content]
    assert len(table) == 1 and "| 错误码变为其他值 |" in table[0].content
    procedure = [r for r in records if "1. 确认当前客户端" in r.content]
    assert len(procedure) == 1 and "4. 若刷新过程中" in procedure[0].content
    fenced = [r for r in records if "```text" in r.content]
    assert len(fenced) == 1 and fenced[0].content.count("```") == 2


def test_subheading_and_document_preamble_inherit_context_and_ignore_code_headings():
    text = (
        "整节前提：先保存工作。\n\n## 安装\n父节限制：不能删除数据。\n\n"
        "### Windows\n仅调查安装提示。\n\n```text\n## 这是示例，不是标题\n\n保留空行\n```\n\n"
        "### macOS\n先确认安装包来源。"
    )
    pieces = split_markdown(text, ChunkPolicy(target_chars=30))
    mac = next(p for p in pieces if p.heading_path == ("安装", "macOS"))
    assert "整节前提：先保存工作。" in mac.ancestor_context
    assert "父节限制：不能删除数据。" in mac.ancestor_context
    code = next(p for p in pieces if "```text" in p.body)
    assert code.heading_path == ("安装", "Windows")
    assert "## 这是示例，不是标题\n\n保留空行" in code.body
    assert code.body.count("```") == 2


def test_paragraph_packing_and_soft_atomic_limit_are_explicit():
    paragraphs = ["甲" * 30, "乙" * 30, "丙" * 30]
    parts = split_markdown("\n\n".join(paragraphs), ChunkPolicy(target_chars=65))
    assert [p.body for p in parts] == ["\n\n".join(paragraphs[:2]), paragraphs[2]]
    table = "| 标题 |\n| --- |\n" + "\n".join(f"| 项目{i} |" for i in range(20))
    parts = split_markdown(table, ChunkPolicy(target_chars=30))
    assert len(parts) == 1 and parts[0].body == table
    with pytest.raises(ValueError, match="Atomic Markdown block too large"):
        split_markdown("长" * 101, ChunkPolicy(target_chars=30, max_atomic_chars=100))


def test_short_faq_remains_one_chunk_and_no_silent_code_truncation():
    doc = read_source(source_paths()["corpus"])[0]
    records = manual_records(doc, source_line=1)
    assert len(records) == 1
    assert records[0].id == "manual:vpn-e102-win2"
    assert "## 注意事项" in records[0].content
    with pytest.raises(ValueError, match="Unclosed Markdown code fence"):
        split_markdown("```text\n未闭合")


def test_unrelated_section_insertion_does_not_rename_existing_chunks():
    doc = long_manual()
    before = manual_records(doc, source_line=1)
    inserted = copy.deepcopy(doc["sections"][-1])
    inserted["section_id"] = "new-appendix"
    inserted["fact_ids"] = ["handbook-vpn-new-appendix"]
    doc["sections"].insert(0, inserted)
    after = manual_records(doc, source_line=1)
    ids = {r.id for r in before}
    assert ids <= {r.id for r in after}
    assert len({r.id for r in after}) == len(after)


def test_section_body_edits_change_only_its_own_chunks():
    doc = long_manual()
    before = manual_records(doc, source_line=1)
    doc["sections"][2]["text"] += "\n\n补充说明：记录可见提示。"
    after = manual_records(doc, source_line=1)

    def unaffected(rows):
        return {r.id: r.content for r in rows if r.metadata["section_id"] != "mac-certificate"}

    assert unaffected(before) == unaffected(after)


@pytest.mark.parametrize("mutation", ["duplicate", "reference", "scope", "blank", "context"])
def test_invalid_section_contract_rejected(mutation):
    doc = long_manual()
    if mutation == "duplicate":
        doc["sections"].append(copy.deepcopy(doc["sections"][0]))
    elif mutation == "reference":
        doc["sections"][0]["related_sections"] = ["does-not-exist"]
    elif mutation == "scope":
        doc["os"] = "Windows 11"  # macOS section cannot override a Windows-only parent.
    elif mutation == "blank":
        doc["sections"][0]["text"] = " "
    else:
        doc["warnings"] = ["警告" * 2000]
    with pytest.raises(ValueError):
        manual_records(doc, source_line=1)


def test_child_cannot_reactivate_withdrawn_parent_or_broaden_specific_scope():
    doc = long_manual()
    doc["status"] = "withdrawn"
    assert all(r.metadata["status"] == "withdrawn" for r in manual_records(doc, source_line=1))
    doc = long_manual()
    doc["sections"] = doc["sections"][:1]
    doc["sections"][0]["related_sections"] = []
    doc["os"] = "Windows 11"
    doc["sections"][0]["os"] = None
    with pytest.raises(ValueError):
        manual_records(doc, source_line=1)


def test_individual_chunks_retrieve_with_correct_conditions_and_bounded_context(settings):
    build_index(settings)
    knowledge = KnowledgeService(settings)
    rows = knowledge.vector.index.records
    win = next(r for r in rows if r["metadata"].get("section_id") == "win2-registration")
    result = knowledge.search(win["retrieval_text"], {"os": "Windows 11", "client_version": "2.0"}, limit=10)
    assert any(e["evidence_id"] == win["id"] for e in result["evidence"])
    assert len(result["context"]) <= knowledge.spec.retrieval.max_context_chars
    assert result["diagnostics"]["total"]["context_chars"] == len(result["context"])
    assert result["diagnostics"]["total"]["adopted_count"] == len(result["evidence"])
    assert all(e["metadata"]["os"] in {None, "Windows 11"} for e in result["evidence"])
    assert all(e["metadata"]["status"] == "active" for e in result["evidence"])
    # Only the returned child, not the other platform's chapter or full parent, enters evidence.
    evidence = next(e for e in result["evidence"] if e["evidence_id"] == win["id"])
    assert "macOS 钥匙串访问提示" not in json.dumps(evidence, ensure_ascii=False)
    wrong = knowledge.search(win["retrieval_text"], {"os": "macOS", "client_version": "2.0"}, limit=10)
    assert all(e["evidence_id"] != win["id"] for e in wrong["evidence"])
    graph = (knowledge.directory / "graph.tsv").read_text()
    assert "## 操作步骤" not in graph


def test_split_policy_version_is_enforced_on_load(settings):
    build_index(settings)
    knowledge = KnowledgeService(settings)
    path = knowledge.directory / "it-manifest.json"
    manifest = json.loads(path.read_text())
    manifest["chunk_policy"]["target_chars"] = 50
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="incompatible"):
        KnowledgeService(settings)


def test_repeated_heading_names_and_duplicate_paragraphs_still_have_unique_ids():
    doc = long_manual()
    section = doc["sections"][0]
    doc["sections"] = [section]
    doc["flows"] = []
    section["related_sections"] = []
    section["text"] = "\n\n".join(["## 重复标题\n" + "相同的段落。" * 20] * 3)
    records = manual_records(doc, source_line=1, policy=ChunkPolicy(target_chars=50))
    assert len(records) == len({r.id for r in records}) == 3
    assert all(r.metadata["oversize_atomic"] for r in records)
    assert all("相同的段落。" in r.content for r in records)


def test_too_large_parent_intro_and_search_profile_fail_explicitly():
    doc = long_manual()
    section = doc["sections"][0]
    doc["sections"] = [section]
    doc["flows"] = []
    section["related_sections"] = []
    section["text"] = "## 父标题\n" + "共用说明" * 600 + "\n\n### 子标题\n具体操作。"
    with pytest.raises(ValueError, match="Ancestor context too large"):
        manual_records(doc, source_line=1)
    section["text"] = "有效的短正文。"
    section["search"]["summary"] = "搜索描述" * 400
    with pytest.raises(ValueError, match="Search profile too long"):
        manual_records(doc, source_line=1)


def test_inspect_chunks_cli_can_select_one_parent(settings, monkeypatch):
    from typer.testing import CliRunner

    from it_helpdesk.cli import app

    build_index(settings)
    monkeypatch.setenv("APP_DATA_DIR", str(settings.app_data_dir))
    monkeypatch.setenv("EMBEDDING_BACKEND", "fake")
    result = CliRunner().invoke(app, ["inspect-chunks", "--parent-id", "handbook-vpn-2026", "--limit", "2"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["matched_chunks"] > len(report["chunks"]) == 2
    assert all(r["metadata"]["parent_id"] == "handbook-vpn-2026" for r in report["chunks"])
