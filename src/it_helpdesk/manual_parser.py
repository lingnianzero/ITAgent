"""H1 document, H2 business unit, H3+ internal structure; no authored flow lists."""

import hashlib
import re
from pathlib import Path

PARSER_VERSION = "markdown-business-units-v1"
FIELD_NAMES = {
    "产品",
    "发布日期",
    "适用系统",
    "客户端版本",
    "状态",
    "资料性质",
    "前置条件",
    "注意事项",
    "错误码／主题",
}
REPEATABLE = {"前置条件", "注意事项"}


def headings(lines: list[str]) -> list[tuple[int, int, str]]:
    found = []
    fence_char, fence_length = None, 0
    for i, line in enumerate(lines):
        fence = re.match(r"^\s{0,3}(`{3,}|~{3,})(.*)$", line)
        if fence_char:
            if fence and fence[1][0] == fence_char and len(fence[1]) >= fence_length and not fence[2].strip():
                fence_char = None
            continue
        if fence:
            fence_char, fence_length = fence[1][0], len(fence[1])
            continue
        heading = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if heading:
            level = len(heading[1])
            if found and level > found[-1][1] + 1:
                raise ValueError("Skipped Markdown heading level")
            found.append((i, level, heading[2]))
    if fence_char:
        raise ValueError("Unclosed Markdown code fence")
    return found


def parse_prefix(lines: list[str]) -> tuple[dict, list[str], int]:
    fields = {}
    position = 0
    for position, line in enumerate(lines):
        if not line.strip():
            continue
        match = re.fullmatch(r">\s*([^：]+)：\s*(.+)", line)
        if match is None:
            break
        name, value = match[1], match[2].strip()
        if name not in FIELD_NAMES:
            raise ValueError(f"Unknown manual property: {name}")
        if name in REPEATABLE:
            fields.setdefault(name, []).append(value)
        elif name in fields:
            raise ValueError(f"Repeated manual property: {name}")
        else:
            fields[name] = value
    else:
        position = len(lines)
    while position < len(lines) and not lines[position].strip():
        position += 1
    return fields, lines[position:], position


def scope(value: str | None):
    return None if value in {None, "通用"} else value


def title_and_id(raw: str) -> tuple[str, str]:
    anchor = re.fullmatch(r"(.+?)\s+\{#([a-z0-9][a-z0-9-]*)\}", raw)
    if anchor:
        return anchor[1], anchor[2]
    return raw, "unit-" + hashlib.sha256(raw.encode()).hexdigest()[:12]


def parse_manual(path: Path) -> dict:
    lines = path.read_text(encoding="utf-8").splitlines()
    structure = headings(lines)
    roots = [h for h in structure if h[1] == 1]
    units = [h for h in structure if h[1] == 2]
    if len(roots) != 1 or not units or structure[0][1] != 1:
        raise ValueError("Manual requires one H1 title and at least one H2 business unit")
    if any(line.strip() for line in lines[: roots[0][0]]):
        raise ValueError("Manual content must begin with H1")
    if any(h[1] > 2 for h in structure if h[0] < units[0][0]):
        raise ValueError("Subheading outside H2 business unit")
    shared, intro, _ = parse_prefix(lines[roots[0][0] + 1 : units[0][0]])
    if not shared.get("产品") or not shared.get("发布日期") or shared.get("资料性质") != "合成演示资料":
        raise ValueError("Manual requires product/date and explicit synthetic-data label")
    doc_id = re.sub(r"^\d+-", "", path.stem)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", doc_id):
        raise ValueError("Manual filename must provide a stable ASCII document ID")
    result = dict(
        fact_id=doc_id,
        source_id=(doc_id + "-2026" if doc_id.startswith("handbook-") else "manual-" + doc_id),
        title=roots[0][2],
        product=shared["产品"],
        entity=shared.get("错误码／主题", shared["产品"]),
        os=scope(shared.get("适用系统")),
        client_version=scope(shared.get("客户端版本")),
        published_at=shared["发布日期"],
        status=shared.get("状态", "active"),
        is_mock=True,
        preconditions=[*shared.get("前置条件", []), *(["\n".join(intro)] if intro else [])],
        warnings=shared.get("注意事项", []),
        sections=[],
        flows=[],
        source_file=path.as_posix(),
        parser_version=PARSER_VERSION,
    )
    for index, (line, _, raw_title) in enumerate(units):
        end = units[index + 1][0] if index + 1 < len(units) else len(lines)
        props, body, offset = parse_prefix(lines[line + 1 : end])
        if not body or not "\n".join(body).strip():
            raise ValueError("H2 business unit must contain body text")
        if any(k in props for k in ("产品", "发布日期", "资料性质")):
            raise ValueError("Document properties cannot change inside a business unit")
        title, sid = title_and_id(raw_title)
        child_titles = [h[2] for h in structure if line < h[0] < end]
        search = dict(
            summary=f"{result['title']} / {title}：" + "；".join(child_titles)[:400],
            questions=[f"关于“{title}”，手册规定哪些条件、步骤和结果分支？"],
            keywords=list(dict.fromkeys([title, props.get("错误码／主题", result["entity"]), *child_titles]))[
                :12
            ],
        )
        section = dict(
            section_id=sid,
            title=title,
            entity=props.get("错误码／主题", result["entity"]),
            text="\n".join(body),
            fact_ids=[doc_id if sid == "section" else f"{doc_id}-{sid}"],
            search=search,
            preconditions=props.get("前置条件", []),
            warnings=props.get("注意事项", []),
            status=props.get("状态", result["status"]),
            source_start_line=line + 2 + offset,
            source_heading_line=line + 1,
        )
        for raw, field in (("适用系统", "os"), ("客户端版本", "client_version")):
            if raw in props:
                section[field] = scope(props[raw])
        result["sections"].append(section)
        result["flows"].append(dict(flow_id=sid, title=title, section_ids=[sid]))
    if len({s["section_id"] for s in result["sections"]}) != len(units):
        raise ValueError("Duplicate H2 business unit identifier")
    return result


def read_manuals(directory: Path) -> list[dict]:
    files = sorted(directory.rglob("*.md"))
    if not files:
        raise ValueError("No Markdown manuals found")
    result = [parse_manual(path) for path in files]
    if len({m["fact_id"] for m in result}) != len(result):
        raise ValueError("Duplicate manual document ID")
    return result
