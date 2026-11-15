"""语料检索接口及本地 JSONL 检索原型；不依赖模型或网络。"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol

from embedding_encoder import EmbeddingEncoder
from vector_index import ExactVectorIndex


def normalize(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).casefold())


def search_terms(text: str) -> Counter[str]:
    """中文二元字组 + 拉丁词。保留词边界，不把中文分词当作已解决。"""
    text = unicodedata.normalize("NFKC", text).casefold()
    terms: list[str] = []
    for run in re.findall(r"[\u4e00-\u9fff]+|[a-z0-9]+(?:[-.,][a-z0-9]+)*", text):
        if re.fullmatch(r"[\u4e00-\u9fff]+", run):
            terms.extend(run[i:i + 2] for i in range(len(run) - 1))
            if len(run) == 1:
                terms.append(run)
        else:
            terms.append(run)
    return Counter(terms)


@dataclass(frozen=True)
class CorpusChunk:
    chunk_id: str
    text: str
    source: str
    title: str = ""
    domain: str = "番茄栽培"
    is_mock: bool = False


@dataclass(frozen=True)
class CorpusHit:
    chunk: CorpusChunk
    score: float  # 仅用于该检索器内部排序，不是答案正确率


class CorpusRetriever(Protocol):
    """以后可由向量库、全文检索服务等实现此接口。"""

    def search(self, query: str, *, limit: int = 3) -> Sequence[CorpusHit]: ...


class LocalCorpusRetriever:
    """小规模语料的 TF-IDF 余弦检索，适合接口联调与本地原型。"""

    def __init__(self, chunks: Sequence[CorpusChunk], *, min_score: float = 0.15) -> None:
        if not isinstance(min_score, int | float) or not 0 <= min_score <= 1:
            raise ValueError("min_score 必须在 0 到 1 之间")
        self.min_score = min_score
        self.chunks = tuple(chunks)
        ids: set[str] = set()
        for chunk in self.chunks:
            for field in ("chunk_id", "text", "source", "domain"):
                value = getattr(chunk, field)
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"语料 {field} 必须是非空字符串")
            if chunk.chunk_id in ids:
                raise ValueError(f"重复的 chunk_id: {chunk.chunk_id}")
            if chunk.domain != "番茄栽培":
                raise ValueError(f"初版只接收番茄栽培语料: {chunk.chunk_id}")
            if not isinstance(chunk.is_mock, bool):
                raise ValueError("is_mock 必须是布尔值")
            if not isinstance(chunk.title, str):
                raise ValueError("title 必须是字符串")
            ids.add(chunk.chunk_id)
        counts = [search_terms(c.title + " " + c.text) for c in self.chunks]
        frequency: Counter[str] = Counter()
        for count in counts:
            frequency.update(count.keys())
        self.idf = {t: math.log((1 + len(counts)) / (1 + n)) + 1
                    for t, n in frequency.items()}
        self.postings: dict[str, list[tuple[int, float]]] = defaultdict(list)
        for index, count in enumerate(counts):
            weights = {t: (1 + math.log(n)) * self.idf[t] for t, n in count.items()}
            length = math.sqrt(sum(w * w for w in weights.values())) or 1
            for term, weight in weights.items():
                self.postings[term].append((index, weight / length))

    @classmethod
    def from_jsonl(cls, path: str | Path, *, min_score: float = 0.15) -> LocalCorpusRetriever:
        chunks = []
        with Path(path).open(encoding="utf-8-sig") as stream:
            for line_number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                    chunks.append(CorpusChunk(**record))
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{path}:{line_number}: 非法语料记录: {exc}") from exc
        return cls(chunks, min_score=min_score)

    def search(self, query: str, *, limit: int = 3) -> list[CorpusHit]:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query 必须是非空字符串")
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise ValueError("limit 必须是正整数")
        weights = {t: (1 + math.log(n)) * self.idf[t]
                   for t, n in search_terms(query).items() if t in self.idf}
        length = math.sqrt(sum(w * w for w in weights.values())) or 1
        scores: dict[int, float] = defaultdict(float)
        for term, weight in weights.items():
            for index, doc_weight in self.postings[term]:
                scores[index] += weight / length * doc_weight
        ranked = sorted(scores.items(), key=lambda item: (-item[1], self.chunks[item[0]].chunk_id))
        return [CorpusHit(self.chunks[index], round(score, 6))
                for index, score in ranked[:limit] if score > 0 and score >= self.min_score]


def load_corpus_jsonl(path: str | Path, *, expected_domain: str = "番茄栽培") -> list[CorpusChunk]:
    """Strictly load corpus chunks and report safe file/line locations."""
    source = Path(path)
    chunks: list[CorpusChunk] = []
    ids: set[str] = set()
    allowed = {"chunk_id", "title", "text", "source", "domain", "is_mock"}
    with source.open(encoding="utf-8-sig") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            location = f"{source}:{line_number}"
            try:
                record = json.loads(line)
                if not isinstance(record, dict):
                    raise ValueError("record must be an object")
                unknown = set(record) - allowed
                if unknown:
                    raise ValueError(f"unknown fields: {sorted(unknown)}")
                record.setdefault("domain", expected_domain)
                chunk = CorpusChunk(**record)
                for name in ("chunk_id", "text", "source", "domain"):
                    value = getattr(chunk, name)
                    if not isinstance(value, str) or not value.strip():
                        raise ValueError(f"{name} must be a non-empty string")
                if not isinstance(chunk.title, str) or not isinstance(chunk.is_mock, bool):
                    raise ValueError("title must be a string and is_mock must be boolean")
                if chunk.domain != expected_domain:
                    raise ValueError(f"domain is not {expected_domain}")
                if chunk.chunk_id in ids:
                    raise ValueError(f"duplicate chunk_id: {chunk.chunk_id}")
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                raise ValueError(f"{location}: invalid corpus record: {exc}") from exc
            ids.add(chunk.chunk_id)
            chunks.append(chunk)
    if not chunks:
        raise ValueError(f"{source}: corpus contains no records")
    return chunks


class VectorCorpusRetriever:
    """Semantic corpus search over a persistent exact-vector index."""

    def __init__(self, index: ExactVectorIndex, encoder: EmbeddingEncoder) -> None:
        if index.manifest.get("data_type") != "corpus":
            raise ValueError("corpus retriever requires a corpus index")
        self.index = index
        self.encoder = encoder

    @classmethod
    def load(
        cls, directory: str | Path, *, encoder: EmbeddingEncoder, source_path: str | Path
    ) -> VectorCorpusRetriever:
        return cls(
            ExactVectorIndex.load(directory, encoder=encoder, source_path=source_path, data_type="corpus"),
            encoder,
        )

    def search(
        self, question: str, *, semantic_query: str = "", limit: int = 5
    ) -> list[CorpusHit]:
        queries = [question]
        if semantic_query.strip() and semantic_query.strip() != question.strip():
            queries.append(semantic_query.strip())
        hits = self.index.search_texts(queries, encoder=self.encoder, limit=limit)
        return [CorpusHit(CorpusChunk(**hit.record), hit.score) for hit in hits]


def build_corpus_index(
    source_path: str | Path, directory: str | Path, *, encoder: EmbeddingEncoder
) -> ExactVectorIndex:
    chunks = load_corpus_jsonl(source_path)
    records = [asdict(chunk) for chunk in chunks]
    texts = [(chunk.title + "\n" + chunk.text).strip() for chunk in chunks]
    index = ExactVectorIndex.build(
        records=records,
        document_texts=texts,
        encoder=encoder,
        source_path=source_path,
        data_type="corpus",
    )
    index.save(directory)
    return index
