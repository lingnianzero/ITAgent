import pytest

from it_helpdesk.ingestion import Piece, split_to_token_budget


def render(piece):
    return (
        "章节："
        + "/".join(piece.heading_path)
        + "\n"
        + (f"步骤{piece.continuation_of}续段\n" if piece.continuation_of else "")
        + piece.body
    )


def test_under_budget_piece_is_unchanged():
    piece = Piece("1. 核对版本。\n2. 记录结果。", ("步骤",), 8, 9)
    assert split_to_token_budget(piece, render, len, 100) == [piece]


def test_steps_keep_numbers_line_ranges_and_complete_source():
    source = "\n".join(f"{i}. 检查设备状态并记录结果。" for i in range(1, 9))
    piece = Piece(source, ("网络调查",), 12, 19)
    parts = split_to_token_budget(piece, render, len, 65)
    assert len(parts) > 1
    assert "".join(p.body for p in parts) == source
    assert all(len(render(p)) <= 65 and p.heading_path == piece.heading_path for p in parts)
    for p in parts:
        assert p.start_line >= 12 and p.end_line <= 19
        assert p.body.rstrip("\n") == "\n".join(source.splitlines()[p.start_line - 12 : p.end_line - 11])


def test_single_long_step_keeps_continuation_identity_without_truncation():
    source = "7. " + "先确认情况。不得关闭校验。" * 20
    parts = split_to_token_budget(Piece(source, ("排障",), 9, 9), render, len, 70)
    assert "".join(p.body for p in parts) == source
    assert all(p.start_line == p.end_line == 9 for p in parts)
    assert all(p.continuation_of == "7." for p in parts[1:])
    assert all(len(render(p)) <= 70 for p in parts)


def test_overflow_table_repeats_headers_and_preserves_every_row():
    header = "| 情况 | 动作 |\n| --- | --- |\n"
    rows = [f"| 现象{i} | 核对后记录，不跳过权限 |\n" for i in range(6)]
    parts = split_to_token_budget(Piece(header + "".join(rows), ("分支",), 3, 10), render, len, 75)
    assert len(parts) == len(rows)
    for i, p in enumerate(parts):
        assert p.body == header + rows[i]
        assert p.start_line == p.end_line == 5 + i
        assert len(render(p)) <= 75


def test_headings_and_conditions_survive_paragraph_refinement():
    source = "### 阶段甲\n" + "保留原文。" * 20 + "\n\n### 阶段乙\n" + "保留步骤。" * 20
    parts = split_to_token_budget(Piece(source, ("业务单元",), 1, 5), render, len, 80)
    assert {p.heading_path for p in parts} == {("业务单元", "阶段甲"), ("业务单元", "阶段乙")}
    assert all(len(render(p)) <= 80 for p in parts)
    assert sum(p.body.count("保留原文。") for p in parts) == 20
    assert sum(p.body.count("保留步骤。") for p in parts) == 20


def test_unsafe_atomic_content_and_excess_background_fail_explicitly():
    with pytest.raises(ValueError, match="Fenced code"):
        split_to_token_budget(Piece("```text\n" + "x" * 200 + "\n```", (), 1, 3), render, len, 60)
    with pytest.raises(ValueError, match="Table header and row"):
        split_to_token_budget(Piece("| 列 |\n| --- |\n| " + "x" * 100 + " |", (), 1, 3), render, len, 60)
    with pytest.raises(ValueError, match="background"):
        split_to_token_budget(Piece("内容" * 100, ("标题" * 100,), 1, 1), render, len, 60)
