"""Deterministic Markdown ingestion with explicit scope; never infer applicability from prose."""

import hashlib
import re
from dataclasses import asdict, dataclass
from typing import Literal

from knowledge_adapter import KnowledgeRecord
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

CORPUS_TEMPLATE_VERSION = "manual-search-content-v5"
SPLITTER_VERSION = "markdown-sections-v1"


class SearchProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str = Field(min_length=1)
    questions: list[str] = Field(min_length=1)
    keywords: list[str] = Field(min_length=1)

    @field_validator("summary")
    @classmethod
    def nonblank_summary(cls, value):
        if not value.strip():
            raise ValueError("search summary cannot be blank")
        return value

    @field_validator("questions", "keywords")
    @classmethod
    def nonblank_items(cls, values):
        if any(not value.strip() for value in values):
            raise ValueError("search items cannot be blank")
        return values


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")
    section_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    title: str = Field(min_length=1)
    text: str = Field(min_length=1)
    entity: str = Field(min_length=1)
    fact_ids: list[str] = Field(min_length=1)
    search: SearchProfile
    os: str | None = None
    client_version: str | None = None
    status: Literal["active", "withdrawn"] = "active"
    preconditions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    related_sections: list[str] = Field(default_factory=list)
    source_start_line: int | None = None
    source_heading_line: int | None = None


class BusinessFlow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    flow_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    title: str = Field(min_length=1)
    section_ids: list[str] = Field(min_length=1)


class Manual(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fact_id: str = Field(min_length=1)
    source_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    product: str = Field(min_length=1)
    entity: str = Field(min_length=1)
    os: str | None
    client_version: str | None
    published_at: str = Field(min_length=1)
    status: Literal["active", "withdrawn"]
    is_mock: bool
    text: str | None = None
    search: SearchProfile | None = None
    sections: list[Section] | None = Field(default=None, min_length=1)
    preconditions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    flows: list[BusinessFlow] = Field(default_factory=list)
    source_file: str | None = None
    parser_version: str | None = None

    @model_validator(mode="after")
    def consistent_sections(self):
        if self.sections is None:
            if self.flows:
                raise ValueError("Explicit flows require sections")
            if not self.text or not self.text.strip() or self.search is None:
                raise ValueError("Short manual requires text and search")
            return self
        if self.text is not None or self.search is not None:
            raise ValueError("Use either text/search or sections, not both")
        ids = [s.section_id for s in self.sections]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate section_id")
        for section in self.sections:
            if any(ref not in ids for ref in section.related_sections):
                raise ValueError("Unknown related section")
            for field in ("os", "client_version"):
                parent = getattr(self, field)
                child = getattr(section, field)
                if field in section.model_fields_set and parent is not None and child != parent:
                    raise ValueError(f"Section cannot broaden or contradict document {field}")
        claimed = set()
        flow_ids = set()
        by_id = {section.section_id: section for section in self.sections}
        for flow in self.flows:
            if not flow.title.strip() or flow.flow_id in flow_ids:
                raise ValueError("Blank flow title or duplicate flow_id")
            flow_ids.add(flow.flow_id)
            scopes = set()
            for sid in flow.section_ids:
                if sid not in by_id or sid in claimed:
                    raise ValueError("Unknown or repeated flow section")
                claimed.add(sid)
                section = by_id[sid]
                scopes.add(
                    tuple(
                        getattr(section, field) if field in section.model_fields_set else getattr(self, field)
                        for field in ("os", "client_version")
                    )
                )
            if len(scopes) != 1:
                raise ValueError("A flow cannot mix system or version scopes")
        for sid in set(by_id) - claimed:
            if sid in flow_ids:
                raise ValueError("Explicit flow_id collides with an implicit section flow")
        return self


@dataclass(frozen=True)
class ChunkPolicy:
    # Character counts, NOT token counts. Lists, tables and fenced blocks remain atomic.
    target_chars: int = 1000
    max_atomic_chars: int = 6000
    max_context_chars: int = 2000
    max_search_chars: int = 1400

    def __post_init__(self):
        if not 1 <= self.target_chars <= self.max_atomic_chars:
            raise ValueError("Invalid chunk size policy")
        if self.max_context_chars < 1 or self.max_search_chars < 1:
            raise ValueError("Invalid context/search size policy")

    def to_dict(self):
        return asdict(self)


DEFAULT_CHUNK_POLICY = ChunkPolicy()


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class Piece:
    body: str
    heading_path: tuple[str, ...]
    start_line: int
    end_line: int
    # Text between an ancestor heading and its subheadings is inherited, never silently dropped.
    ancestor_context: tuple[str, ...] = ()


def markdown_blocks(text: str) -> list[Piece]:
    """Read ATX headings outside fences; keep contiguous lists and tables intact."""
    lines = text.splitlines()
    blocks = []
    headings: list[tuple[int, str, list[str]]] = []
    pending: list[str] = []
    preamble: list[str] = []
    start = 1
    fence_char = None
    fence_length = 0

    def flush(end):
        nonlocal pending
        if not pending or not "\n".join(pending).strip():
            pending = []
            return
        body = "\n".join(pending)
        ancestors = (
            tuple([*preamble, *("\n\n".join(h[2]) for h in headings[:-1] if h[2])]) if headings else ()
        )
        blocks.append(Piece(body, tuple(h[1] for h in headings), start, end, ancestors))
        if headings:
            headings[-1][2].append(body)
        else:
            preamble.append(body)
        pending = []

    for line_no, line in enumerate(lines, 1):
        fence = re.match(r"^\s{0,3}(`{3,}|~{3,})(.*)$", line)
        if fence_char:
            pending.append(line)
            if fence and fence[1][0] == fence_char and len(fence[1]) >= fence_length and not fence[2].strip():
                fence_char = None
            continue
        heading = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if heading:
            flush(line_no - 1)
            level = len(heading[1])
            while headings and headings[-1][0] >= level:
                headings.pop()
            headings.append((level, heading[2], []))
            continue
        if not line.strip():
            flush(line_no - 1)
            continue
        if not pending:
            start = line_no
        pending.append(line)
        if fence:
            fence_char, fence_length = fence[1][0], len(fence[1])
    if fence_char:
        raise ValueError("Unclosed Markdown code fence")
    flush(len(lines))
    return blocks


def split_markdown(text: str, policy: ChunkPolicy = DEFAULT_CHUNK_POLICY) -> list[Piece]:
    if len(text) <= policy.target_chars:
        # Small FAQs/procedures remain whole, even when they contain multiple headings.
        # Still parse to reject unfinished fences consistently.
        markdown_blocks(text)
        return [Piece(text, (), 1, len(text.splitlines()))]
    blocks = markdown_blocks(text)
    pieces: list[Piece] = []
    for block in blocks:
        if len(block.body) > policy.max_atomic_chars:
            raise ValueError("Atomic Markdown block too large; add paragraph/section boundaries")
        if (
            pieces
            and pieces[-1].heading_path == block.heading_path
            and pieces[-1].ancestor_context == block.ancestor_context
            and len(pieces[-1].body) + len(block.body) + 2 <= policy.target_chars
        ):
            pieces[-1].body += "\n\n" + block.body
            pieces[-1].end_line = block.end_line
        else:
            pieces.append(block)
    if not pieces:
        raise ValueError("Manual text must contain readable content")
    return pieces


def manual_records(
    fact: dict, *, source_line: int, policy: ChunkPolicy = DEFAULT_CHUNK_POLICY
) -> list[KnowledgeRecord]:
    try:
        manual = Manual.model_validate(fact)
    except ValidationError as exc:
        # Do not silently fall back to a full-document embedding when search metadata is invalid.
        raise ValueError(f"Invalid manual/search schema: {fact.get('fact_id', 'unknown')}") from exc
    legacy = manual.sections is None or (
        len(manual.sections) == 1 and manual.sections[0].section_id == "section"
    )
    sections = manual.sections or [
        Section(
            section_id="section",
            title="处理说明",
            text=manual.text,
            entity=manual.entity,
            fact_ids=[manual.fact_id],
            search=manual.search,
        )
    ]
    records = []
    for section in sections:
        os_name = section.os if "os" in section.model_fields_set else manual.os
        version = (
            section.client_version if "client_version" in section.model_fields_set else manual.client_version
        )
        status = "withdrawn" if "withdrawn" in (manual.status, section.status) else "active"
        preconditions = list(dict.fromkeys([*manual.preconditions, *section.preconditions]))
        warnings = list(dict.fromkeys([*manual.warnings, *section.warnings]))
        if any(
            not s.strip()
            for s in [
                section.title,
                section.text,
                section.entity,
                *section.fact_ids,
                *preconditions,
                *warnings,
            ]
        ):
            raise ValueError("Manual fields and context must not be blank")
        context = "\n".join(
            [*(f"前置条件：{s}" for s in preconditions), *(f"注意事项：{s}" for s in warnings)]
        )
        if len(context) > policy.max_context_chars:
            raise ValueError("Inherited context too large; simplify section scope")
        conditions = (
            f"产品：{manual.product}；错误码／主题：{section.entity}；"
            f"适用系统：{os_name or '通用'}；客户端版本：{version or '通用'}；状态：{status}"
        )
        pieces = split_markdown(section.text, policy)
        seen = {}
        for index, piece in enumerate(pieces):
            # Content-based suffix survives insertion of unrelated sections. Duplicate pieces get a counter.
            signature = sha("/".join(piece.heading_path) + "\n" + piece.body)[:12]
            seen[signature] = seen.get(signature, 0) + 1
            suffix = signature if seen[signature] == 1 else f"{signature}-{seen[signature]}"
            cid = (
                f"{manual.fact_id}:section"
                if legacy and len(pieces) == 1
                else f"{manual.fact_id}:{section.section_id}:{suffix}"
            )
            heading = " / ".join([section.title, *piece.heading_path])
            ancestor = "\n\n".join(piece.ancestor_context)
            if len(ancestor) + len(context) > policy.max_context_chars:
                raise ValueError("Ancestor context too large; move shared conditions into metadata")
            retrieval = (
                f"标题：{manual.title}\n{conditions}\n章节：{heading}\n"
                f"检索摘要：{section.search.summary}\n常见提问：\n"
                + "\n".join(f"- {q}" for q in section.search.questions)
                + "\n检索词："
                + "；".join(section.search.keywords)
            )
            if len(retrieval) > policy.max_search_chars - 200:
                raise ValueError("Search profile too long; shorten summary/questions/keywords")
            # Different chunks of a section must not all encode the same document-level description.
            if len(pieces) > 1:
                retrieval += "\n本块原文：\n" + piece.body
            if len(retrieval) > policy.max_search_chars:
                # Full source remains in content; bounded excerpt is explicitly marked, never an LLM summary.
                label = "\n[检索文本节选；完整内容见正文]"
                retrieval = retrieval[: policy.max_search_chars - len(label)] + label
            body = (f"## {heading}\n" if not legacy or len(pieces) > 1 else "") + piece.body
            content = (
                f"# {manual.title}\n{conditions}\n发布日期：{manual.published_at}\n"
                f"资料性质：{'合成演示资料' if manual.is_mock else '未标记为模拟'}\n"
                + (context + "\n" if context else "")
                + ("上级章节说明：\n" + ancestor + "\n" if ancestor else "")
                + "\n"
                + body
            )
            source = (
                f"synthetic://{manual.source_id}#{section.section_id}:L{piece.start_line}-L{piece.end_line}"
            )
            metadata = {
                "fact_id": manual.fact_id,
                "source_id": manual.source_id,
                "title": manual.title,
                "text": piece.body,
                "product": manual.product,
                "entity": section.entity,
                "os": os_name,
                "client_version": version,
                "published_at": manual.published_at,
                "status": status,
                "is_mock": manual.is_mock,
                "source_collection": "corpus",
                "chunk_id": cid,
                "parent_id": manual.source_id,
                "section": heading,
                "section_id": section.section_id,
                "heading_path": list(piece.heading_path),
                "fact_ids": section.fact_ids,
                "preconditions": preconditions,
                "warnings": warnings,
                "related_sections": section.related_sections,
                "source_location": (
                    f"{manual.source_file}:{section.source_start_line + piece.start_line - 1}"
                    if manual.source_file and section.source_start_line
                    else f"structured-input:{source_line}"
                ),
                "source_lines": (
                    [
                        section.source_start_line + piece.start_line - 1,
                        section.source_start_line + piece.end_line - 1,
                    ]
                    if section.source_start_line
                    else None
                ),
                "source_heading_line": section.source_heading_line,
                "parser_version": manual.parser_version,
                "section_lines": [piece.start_line, piece.end_line],
                "part_index": index + 1,
                "part_count": len(pieces),
                "body_chars": len(piece.body),
                "oversize_atomic": len(piece.body) > policy.target_chars,
                "splitter_version": SPLITTER_VERSION,
                "corpus_template_version": CORPUS_TEMPLATE_VERSION,
                "content_hash": sha(content),
                "retrieval_text_hash": sha(retrieval),
            }
            if len(pieces) > 1:
                content += (
                    f"\n分段提示：本节第 {index + 1}/{len(pieces)} 块。"
                    "本块不是完整流程；实际补齐范围以检索结果 flows 和流程完整性提示为准。"
                )
                metadata["content_hash"] = sha(content)
            records.append(
                KnowledgeRecord(
                    id=f"manual:{manual.fact_id}" if legacy and len(pieces) == 1 else f"manual:{cid}",
                    source_kind="manual",
                    retrieval_text=retrieval,
                    content=content,
                    source=source,
                    domain="it_helpdesk",
                    is_mock=manual.is_mock,
                    metadata=metadata,
                    # Keep only this section's search profile/body, not the entire multi-section document.
                    payload={
                        "fact_id": manual.fact_id,
                        "section_id": section.section_id,
                        "text": piece.body,
                        "search": section.search.model_dump(),
                    },
                )
            )
    for record in records:
        peers = [
            r.metadata["chunk_id"]
            for r in records
            if r.metadata["section_id"] == record.metadata["section_id"]
        ]
        position = peers.index(record.metadata["chunk_id"])
        record.metadata["previous_chunk_id"] = peers[position - 1] if position else None
        record.metadata["next_chunk_id"] = peers[position + 1] if position + 1 < len(peers) else None
    # Explicit flows can span several chapters; otherwise each scoped section is its own unit.
    flow_for_section = {sid: flow for flow in manual.flows for sid in flow.section_ids}
    section_ids = [section.section_id for section in sections]
    for record in records:
        sid = record.metadata["section_id"]
        flow = flow_for_section.get(sid)
        members = flow.section_ids if flow else [sid]
        ordered = sorted(
            (r for r in records if r.metadata["section_id"] in members),
            key=lambda r: (members.index(r.metadata["section_id"]), r.metadata["part_index"]),
        )
        record.metadata.update(
            flow_id=f"{manual.fact_id}:{flow.flow_id if flow else sid}",
            flow_title=flow.title if flow else sections[section_ids.index(sid)].title,
            flow_section_ids=members,
            flow_evidence_ids=[r.id for r in ordered],
            flow_grouping="heading_hierarchy"
            if manual.parser_version
            else "explicit"
            if flow
            else "section_default",
        )
    return records
