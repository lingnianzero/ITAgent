import json

import pytest

from it_helpdesk.ingestion import ChunkPolicy, manual_records
from it_helpdesk.manual_parser import parse_manual, read_manuals
from it_helpdesk.retrieval import KnowledgeService, build_index, source_hashes, source_paths

HEADER = """# VPN 支持手册

> 产品：vpn
> 发布日期：2026-11-16
> 资料性质：合成演示资料
> 适用系统：通用
> 客户端版本：通用
> 注意事项：不得关闭证书校验。

本手册是模拟资料，先记录现象再决定操作。

"""
WINDOWS = """## Windows E102 排障

> 适用系统：Windows 11
> 客户端版本：2.0
> 错误码／主题：E102
> 前置条件：先确认设备归属。

### 前置检查
确认当前设备和登记状态。

### 操作步骤
1. 刷新登记。
2. 重新连接。

### 结果分支
成功则验证业务，失败则记录结果并经授权升级。
"""
MAC = """
## Mac E102 排障

> 适用系统：macOS
> 客户端版本：2.0
> 错误码／主题：E102

### 证书访问
记录钥匙串提示，不套用 Windows 步骤。
"""


def write_manual(tmp_path, text=HEADER + WINDOWS + MAC):
    path = tmp_path / "vpn-guide.md"
    path.write_text(text, encoding="utf-8")
    return path


def test_only_manual_text_produces_units_search_and_dependencies(tmp_path):
    path = write_manual(tmp_path)
    assert '"flows"' not in path.read_text() and "section_ids" not in path.read_text()
    doc = parse_manual(path)
    assert len(doc["sections"]) == len(doc["flows"]) == 2
    assert doc["sections"][0]["os"] == "Windows 11"
    assert doc["sections"][1]["os"] == "macOS"
    assert "前置检查" in doc["sections"][0]["search"]["summary"]
    assert all(len(flow["section_ids"]) == 1 for flow in doc["flows"])
    records = manual_records(doc, source_line=1, policy=ChunkPolicy(target_chars=40))
    win = [r for r in records if r.metadata["os"] == "Windows 11"]
    assert len(win) > 1
    for record in win:
        assert record.metadata["flow_grouping"] == "heading_hierarchy"
        assert record.metadata["flow_evidence_ids"] == [r.id for r in win]
        assert "先确认设备归属" in record.content
        assert "不得关闭证书校验" in record.content
        assert "本手册是模拟资料" in record.content
        assert "记录钥匙串提示" not in record.content
        start, end = record.metadata["source_lines"]
        assert record.metadata["text"] == "\n".join(path.read_text().splitlines()[start - 1 : end])
        assert record.metadata["source_location"] == f"{path}:{start}"


def test_heading_inside_fence_is_not_business_unit_and_blockquote_example_not_property(tmp_path):
    doc = parse_manual(
        write_manual(
            tmp_path,
            HEADER
            + WINDOWS
            + """
### 示例
```markdown
## 假业务标题
> 适用系统：macOS
```

> 适用系统：这只是原文引用，不是章节头属性。
""",
        )
    )
    assert len(doc["flows"]) == 1
    assert doc["sections"][0]["os"] == "Windows 11"
    assert "## 假业务标题" in doc["sections"][0]["text"]


@pytest.mark.parametrize(
    "text",
    [
        "没有任何标题的资料",
        HEADER,
        HEADER + "#### 跳过业务层\n内容",
        HEADER + "## 空单元\n> 状态：active\n",
        HEADER + WINDOWS + "\n# 第二个文档标题\n内容",
        HEADER + WINDOWS + "\n## Windows E102 排障\n重复单元",
        HEADER + WINDOWS + "\n```text\n未闭合",
        HEADER + "## 错误属性\n> 不认识的属性：x\n内容",
        HEADER + "## 重复属性\n> 状态：active\n> 状态：active\n内容",
        HEADER + "## 不能换产品\n> 产品：software\n内容",
    ],
)
def test_invalid_structure_fails_explicitly(tmp_path, text):
    with pytest.raises(ValueError):
        parse_manual(write_manual(tmp_path, text))


def test_anchor_optional_and_unrelated_insert_does_not_rename_unit(tmp_path):
    first = parse_manual(write_manual(tmp_path))
    changed = parse_manual(write_manual(tmp_path, HEADER + "## 新的独立流程\n其他内容。\n" + WINDOWS + MAC))
    assert first["sections"][0]["section_id"] == changed["sections"][1]["section_id"]
    anchored = parse_manual(
        write_manual(
            tmp_path, HEADER + WINDOWS.replace("## Windows E102 排障", "## Windows E102 排障 {#win-e102}")
        )
    )
    assert anchored["sections"][0]["section_id"] == "win-e102"


def test_directory_fingerprint_detects_add_remove_rename_and_edit(monkeypatch, tmp_path):
    paths = source_paths()
    directory = tmp_path / "manuals"
    directory.mkdir()
    path = write_manual(directory)
    monkeypatch.setattr("it_helpdesk.retrieval.source_paths", lambda: {**paths, "corpus": directory})
    original = source_hashes()["corpus"]
    other = directory / "another.md"
    other.write_text(path.read_text())
    assert source_hashes()["corpus"] != original
    other.unlink()
    assert source_hashes()["corpus"] == original
    path.rename(directory / "renamed.md")
    assert source_hashes()["corpus"] != original
    with pytest.raises(ValueError, match="No Markdown"):
        read_manuals(tmp_path / "empty")


def test_hierarchy_to_index_to_complete_context_end_to_end(settings, monkeypatch, tmp_path):
    directory = tmp_path / "raw"
    directory.mkdir()
    path = write_manual(directory, HEADER + WINDOWS + MAC)
    # Force long content with many paragraphs so default ingestion actually cuts a single H2 unit.
    path.write_text(
        path.read_text().replace(
            "确认当前设备和登记状态。",
            "\n\n".join(f"调查阶段{i}：" + "确认当前设备和登记状态，不提供密码。" * 8 for i in range(8)),
        )
    )
    paths = source_paths()
    monkeypatch.setattr("it_helpdesk.retrieval.source_paths", lambda: {**paths, "corpus": directory})
    build_index(settings)
    knowledge = KnowledgeService(settings)
    unit_map = json.loads((knowledge.directory / "business-units.json").read_text())
    assert len(unit_map) == 2 and all(u["derived_by"] == "heading_hierarchy" for u in unit_map)
    seed = next(r for r in knowledge.vector.index.records if "操作步骤" in r["metadata"]["section"])
    result = knowledge.search(seed["retrieval_text"], {"os": "Windows 11", "client_version": "2.0"}, limit=10)
    entry = next(e for e in result["flow_entries"] if e["flow_id"] == seed["metadata"]["flow_id"])
    result = knowledge.get_business_flow(
        entry["flow_id"], entry["index_version"], {"os": "Windows 11", "client_version": "2.0"}
    )
    assert result["flows"][0]["complete"]
    assert "成功则验证业务" in result["context"]
    assert "记录钥匙串提示" not in result["context"]
    assert "不得关闭证书校验" in result["context"]
    path.write_text(path.read_text() + "\n")
    with pytest.raises(ValueError, match="Source changed"):
        knowledge.search("E102")


def test_invalid_manual_cannot_publish_over_old_index(settings, monkeypatch, tmp_path):
    build_index(settings)
    before = (settings.app_data_dir / "current-index.json").read_bytes()
    paths = source_paths()
    directory = tmp_path / "invalid"
    directory.mkdir()
    write_manual(directory, HEADER + "## 缺少正文")
    monkeypatch.setattr("it_helpdesk.retrieval.source_paths", lambda: {**paths, "corpus": directory})
    with pytest.raises(ValueError, match="body text"):
        build_index(settings)
    assert (settings.app_data_dir / "current-index.json").read_bytes() == before
