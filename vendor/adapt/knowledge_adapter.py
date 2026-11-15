"""Pluggable knowledge sources sharing one embedding index and global ranking."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

from corpus_adapter import CorpusChunk, load_corpus_jsonl
from embedding_encoder import EmbeddingEncoder
from qa_adapter import DOMAIN, QALoadIssue, QAPair, load_qa_jsonl
from vector_index import ExactVectorIndex

RECORD_SCHEMA_VERSION = "2"


@dataclass(frozen=True)
class KnowledgeRecord:
    id: str
    source_kind: str
    retrieval_text: str
    content: str
    source: str
    domain: str
    is_mock: bool = False
    is_verified: bool | None = None
    metadata: dict = field(default_factory=dict)
    payload: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("id", "source_kind", "retrieval_text", "content", "source", "domain"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"knowledge {name} must be a non-empty string")
        if not self.id.startswith(self.source_kind + ":") or not self.id[len(self.source_kind) + 1:]:
            raise ValueError("knowledge ID must include its source kind and native ID")
        if not isinstance(self.is_mock, bool) or (
            self.is_verified is not None and not isinstance(self.is_verified, bool)
        ):
            raise ValueError("invalid knowledge mock/verification flags")
        if not isinstance(self.metadata, dict) or not isinstance(self.payload, dict):
            raise ValueError("knowledge metadata and payload must be objects")

    @classmethod
    def from_corpus(cls, chunk: CorpusChunk) -> KnowledgeRecord:
        return cls(
            id="corpus:" + chunk.chunk_id, source_kind="corpus",
            retrieval_text=(chunk.title + "\n" + chunk.text).strip(), content=chunk.text,
            source=chunk.source, domain=chunk.domain, is_mock=chunk.is_mock,
            metadata={"chunk_id": chunk.chunk_id, "title": chunk.title, "domain": chunk.domain},
            payload=asdict(chunk),
        )

    @classmethod
    def from_qa(cls, pair: QAPair) -> KnowledgeRecord:
        content = json.dumps(
            {"question": pair.question, "reference_answer": pair.reference_answer, "evidence": pair.evidence},
            ensure_ascii=False,
        )
        metadata = {
            **pair.metadata, "qa_id": pair.id, "domain": pair.domain, "entities": list(pair.entities),
            "question_type": pair.question_type, "original_record_id": pair.original_record_id,
            "source_name": pair.source_name, "language": pair.language,
        }
        return cls(
            id="qa:" + pair.id, source_kind="qa", retrieval_text=pair.retrieval_text(), content=content,
            source=pair.source, domain=pair.domain, is_mock=pair.is_mock, is_verified=pair.is_verified,
            metadata=metadata, payload=pair.to_record(),
        )

    @classmethod
    def from_record(cls, record: Mapping) -> KnowledgeRecord:
        try:
            return cls(**record)
        except TypeError as exc:
            raise ValueError("invalid knowledge record fields") from exc

    @property
    def evidence_metadata(self) -> dict:
        return dict(self.metadata)


@dataclass(frozen=True)
class KnowledgeHit:
    record: KnowledgeRecord
    score: float


@runtime_checkable
class KnowledgeSourceAdapter(Protocol):
    source_kind: str
    template_version: str

    def load(
        self, path: str | Path, *, domain: str, on_error: str = "raise"
    ) -> tuple[Sequence[KnowledgeRecord], Sequence[object]]: ...


class CorpusSourceAdapter:
    source_kind = "corpus"
    template_version = "title-text-v1"

    def load(self, path: str | Path, *, domain: str, on_error: str = "raise") -> tuple[list[KnowledgeRecord], list]:
        if on_error not in {"raise", "skip"}:
            raise ValueError("on_error must be raise or skip")
        records = [KnowledgeRecord.from_corpus(chunk) for chunk in load_corpus_jsonl(path, expected_domain=domain)]
        return records, []


class QASourceAdapter:
    source_kind = "qa"
    template_version = "question-entities-type-v1"

    def load(
        self, path: str | Path, *, domain: str, on_error: str = "raise"
    ) -> tuple[list[KnowledgeRecord], list[QALoadIssue]]:
        pairs, issues = load_qa_jsonl(path, on_error=on_error, expected_domain=domain)
        return [KnowledgeRecord.from_qa(pair) for pair in pairs], issues


DEFAULT_SOURCE_ADAPTERS: dict[str, KnowledgeSourceAdapter] = {
    "corpus": CorpusSourceAdapter(), "qa": QASourceAdapter(),
}
DOCUMENT_TEMPLATES = {kind: adapter.template_version for kind, adapter in DEFAULT_SOURCE_ADAPTERS.items()}


def _source_paths(sources: Mapping[str, str | Path]) -> dict[str, Path]:
    if not sources:
        raise ValueError("at least one knowledge source is required")
    result: dict[str, Path] = {}
    for kind, path in sources.items():
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError("knowledge source kinds must be non-empty strings")
        normalized = kind.strip()
        if ":" in normalized:
            raise ValueError("knowledge source kinds must not contain ':'")
        if normalized in result:
            raise ValueError("duplicate normalized knowledge source kind")
        result[normalized] = Path(path)
    if len({path.resolve() for path in result.values()}) != len(result):
        raise ValueError("knowledge sources must be different files")
    return result


def _legacy_sources(corpus_source: str | Path | None, qa_source: str | Path | None) -> dict[str, Path]:
    return _source_paths({
        kind: path for kind, path in (("corpus", corpus_source), ("qa", qa_source)) if path is not None
    })


def _adapter_templates(
    paths: Mapping[str, Path], adapters: Mapping[str, KnowledgeSourceAdapter],
) -> dict[str, str]:
    if set(paths) != set(adapters):
        raise ValueError("every source requires exactly one source adapter")
    templates: dict[str, str] = {}
    for kind in paths:
        adapter = adapters[kind]
        if adapter.source_kind != kind:
            raise ValueError("source adapter kind does not match its registry key")
        if not isinstance(adapter.template_version, str) or not adapter.template_version.strip():
            raise ValueError("source adapter template_version must be a non-empty string")
        templates[kind] = adapter.template_version.strip()
    return templates


class KnowledgeVectorRetriever:
    def __init__(self, index: ExactVectorIndex, encoder: EmbeddingEncoder) -> None:
        if index.manifest.get("data_type") != "knowledge":
            raise ValueError("knowledge retriever requires a unified knowledge index; rebuild it")
        self.domain = index.manifest.get("domain_id")
        if not isinstance(self.domain, str) or not self.domain:
            raise ValueError("knowledge index is missing its domain identity; rebuild it")
        ids: set[str] = set()
        for value in index.records:
            record = KnowledgeRecord.from_record(value)
            if record.domain != self.domain:
                raise ValueError("knowledge record domain does not match index domain")
            if record.id in ids:
                raise ValueError("duplicate knowledge record ID")
            ids.add(record.id)
        self.index = index
        self.encoder = encoder

    @classmethod
    def load_sources(
        cls, directory: str | Path, *, encoder: EmbeddingEncoder, sources: Mapping[str, str | Path],
        adapters: Mapping[str, KnowledgeSourceAdapter], domain: str,
    ) -> KnowledgeVectorRetriever:
        paths = _source_paths(sources)
        templates = _adapter_templates(paths, adapters)
        index = ExactVectorIndex.load(
            directory, encoder=encoder, data_type="knowledge", source_paths=paths,
            record_schema_version=RECORD_SCHEMA_VERSION, document_templates=templates, domain_id=domain,
        )
        return cls(index, encoder)

    @classmethod
    def load(
        cls, directory: str | Path, *, encoder: EmbeddingEncoder,
        corpus_source: str | Path | None = None, qa_source: str | Path | None = None,
        domain: str = DOMAIN,
    ) -> KnowledgeVectorRetriever:
        sources = _legacy_sources(corpus_source, qa_source)
        adapters = {kind: DEFAULT_SOURCE_ADAPTERS[kind] for kind in sources}
        return cls.load_sources(directory, encoder=encoder, sources=sources, adapters=adapters, domain=domain)

    def search(self, question: str, *, semantic_query: str = "", limit: int = 8) -> list[KnowledgeHit]:
        queries = [question]
        if semantic_query.strip() and semantic_query.strip() != question.strip():
            queries.append(semantic_query.strip())
        hits = self.index.search_texts(queries, encoder=self.encoder, limit=limit)
        return [KnowledgeHit(KnowledgeRecord.from_record(hit.record), hit.score) for hit in hits]


def build_knowledge_index(
    directory: str | Path, *, encoder: EmbeddingEncoder, sources: Mapping[str, str | Path],
    adapters: Mapping[str, KnowledgeSourceAdapter], domain: str, on_error: str = "raise",
) -> tuple[ExactVectorIndex, list[object]]:
    paths = _source_paths(sources)
    templates = _adapter_templates(paths, adapters)
    records: list[KnowledgeRecord] = []
    issues: list[object] = []
    for kind in sorted(paths):
        adapter = adapters[kind]
        loaded, source_issues = adapter.load(paths[kind], domain=domain, on_error=on_error)
        for record in loaded:
            if not isinstance(record, KnowledgeRecord):
                raise ValueError("source adapters must return KnowledgeRecord values")
            if record.source_kind != kind:
                raise ValueError("knowledge record kind does not match its source adapter")
            if record.domain != domain:
                raise ValueError("knowledge record domain does not match the configured domain")
            records.append(record)
        issues.extend(source_issues)
    ids = [record.id for record in records]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate knowledge IDs across configured sources")
    index = ExactVectorIndex.build(
        records=[asdict(record) for record in records], document_texts=[record.retrieval_text for record in records],
        encoder=encoder, data_type="knowledge", source_paths=paths,
        record_schema_version=RECORD_SCHEMA_VERSION, document_templates=templates, domain_id=domain,
    )
    index.save(directory)
    return index, issues


def build_vector_index(
    directory: str | Path, *, encoder: EmbeddingEncoder,
    corpus_source: str | Path | None = None, qa_source: str | Path | None = None,
    on_error: str = "raise", domain: str = DOMAIN,
) -> tuple[ExactVectorIndex, list[QALoadIssue]]:
    """Backward-compatible corpus/QA convenience wrapper."""
    sources = _legacy_sources(corpus_source, qa_source)
    adapters = {kind: DEFAULT_SOURCE_ADAPTERS[kind] for kind in sources}
    index, issues = build_knowledge_index(
        directory, encoder=encoder, sources=sources, adapters=adapters, domain=domain, on_error=on_error,
    )
    return index, list(issues)
