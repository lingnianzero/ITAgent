"""Strict QA JSONL loading and semantic retrieval adaptation."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path

from embedding_encoder import EmbeddingEncoder
from vector_index import ExactVectorIndex

DOMAIN = "番茄栽培"
REQUIRED_FIELDS = {"id", "question", "reference_answer", "evidence", "entities", "question_type", "source"}
KNOWN_FIELDS = REQUIRED_FIELDS | {
    "answer_keywords", "chunk_id", "difficulty", "language", "original_record_id", "source_name",
    "domain", "is_verified", "is_mock",
}


@dataclass(frozen=True)
class QAPair:
    id: str
    question: str
    reference_answer: str
    evidence: str
    entities: tuple[str, ...]
    question_type: str
    source: str
    original_record_id: str = ""
    source_name: str = ""
    language: str = ""
    domain: str = DOMAIN
    is_verified: bool | None = None
    is_mock: bool = False
    metadata: dict = field(default_factory=dict)

    @classmethod
    def from_record(cls, record: Mapping, *, expected_domain: str = DOMAIN) -> QAPair:
        if not isinstance(record, Mapping):
            raise ValueError("record must be an object")
        missing = REQUIRED_FIELDS - set(record)
        unknown = set(record) - KNOWN_FIELDS
        if missing:
            raise ValueError(f"missing fields: {sorted(missing)}")
        if unknown:
            raise ValueError(f"unknown fields: {sorted(unknown)}")
        for name in ("id", "question", "reference_answer", "evidence", "question_type", "source"):
            if not isinstance(record[name], str) or not record[name].strip():
                raise ValueError(f"{name} must be a non-empty string")
        entities = record["entities"]
        if not isinstance(entities, list) or any(not isinstance(item, str) or not item.strip() for item in entities):
            raise ValueError("entities must be a list of non-empty strings")
        domain = record.get("domain", expected_domain)
        if domain != expected_domain:
            raise ValueError(f"domain is not {expected_domain}")
        verified = record.get("is_verified")
        if verified is not None and not isinstance(verified, bool):
            raise ValueError("is_verified must be boolean or null")
        is_mock = record.get("is_mock", False)
        if not isinstance(is_mock, bool):
            raise ValueError("is_mock must be boolean")
        metadata = {key: record[key] for key in record if key not in REQUIRED_FIELDS | {
            "original_record_id", "source_name", "language", "domain", "is_verified", "is_mock"
        }}
        return cls(
            id=record["id"].strip(),
            question=record["question"].strip(),
            reference_answer=record["reference_answer"].strip(),
            evidence=record["evidence"].strip(),
            entities=tuple(item.strip() for item in entities),
            question_type=record["question_type"].strip(),
            source=record["source"].strip(),
            original_record_id=str(record.get("original_record_id", "")).strip(),
            source_name=str(record.get("source_name", "")).strip(),
            language=str(record.get("language", "")).strip(),
            domain=domain,
            is_verified=verified,
            is_mock=is_mock,
            metadata=metadata,
        )

    def to_record(self) -> dict:
        record = asdict(self)
        record["entities"] = list(self.entities)
        return record

    def retrieval_text(self) -> str:
        parts = [self.question, " ".join(self.entities), self.question_type]
        return "\n".join(part for part in parts if part)


@dataclass(frozen=True)
class QALoadIssue:
    path: str
    line: int
    error_type: str


def load_qa_jsonl(
    path: str | Path, *, on_error: str = "raise", expected_domain: str = DOMAIN,
) -> tuple[list[QAPair], list[QALoadIssue]]:
    if on_error not in {"raise", "skip"}:
        raise ValueError("on_error must be raise or skip")
    source = Path(path)
    pairs: list[QAPair] = []
    issues: list[QALoadIssue] = []
    ids: set[str] = set()
    with source.open(encoding="utf-8-sig") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                pair = QAPair.from_record(json.loads(line), expected_domain=expected_domain)
                if pair.id in ids:
                    raise ValueError("duplicate QA id")
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                issue = QALoadIssue(str(source), line_number, type(exc).__name__)
                issues.append(issue)
                if on_error == "raise":
                    raise ValueError(
                        f"{source}:{line_number}: invalid QA record ({type(exc).__name__})"
                    ) from exc
                continue
            ids.add(pair.id)
            pairs.append(pair)
    if not pairs:
        raise ValueError(f"{source}: QA source contains no valid records")
    return pairs, issues


@dataclass(frozen=True)
class QAHit:
    pair: QAPair
    score: float


class QAVectorRetriever:
    def __init__(self, index: ExactVectorIndex, encoder: EmbeddingEncoder) -> None:
        if index.manifest.get("data_type") != "qa":
            raise ValueError("QA retriever requires a QA index")
        self.index = index
        self.encoder = encoder

    @classmethod
    def load(
        cls, directory: str | Path, *, encoder: EmbeddingEncoder, source_path: str | Path
    ) -> QAVectorRetriever:
        return cls(
            ExactVectorIndex.load(directory, encoder=encoder, source_path=source_path, data_type="qa"),
            encoder,
        )

    def search(self, question: str, *, semantic_query: str = "", limit: int = 3) -> list[QAHit]:
        queries = [question]
        if semantic_query.strip() and semantic_query.strip() != question.strip():
            queries.append(semantic_query.strip())
        hits = self.index.search_texts(queries, encoder=self.encoder, limit=limit)
        return [QAHit(QAPair(**{**hit.record, "entities": tuple(hit.record["entities"])}), hit.score) for hit in hits]


def build_qa_index(
    source_path: str | Path, directory: str | Path, *, encoder: EmbeddingEncoder, on_error: str = "raise"
) -> tuple[ExactVectorIndex, list[QALoadIssue]]:
    pairs, issues = load_qa_jsonl(source_path, on_error=on_error)
    index = ExactVectorIndex.build(
        records=[pair.to_record() for pair in pairs],
        document_texts=[pair.retrieval_text() for pair in pairs],
        encoder=encoder,
        source_path=source_path,
        data_type="qa",
    )
    index.save(directory)
    return index, issues
