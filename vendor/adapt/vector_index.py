"""Small persistent NumPy exact-cosine index with a validated manifest."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from embedding_encoder import EmbeddingEncoder, l2_normalize

INDEX_FORMAT_VERSION = "3"
NORMALIZATION = "l2"
SIMILARITY = "cosine_inner_product"


def source_fingerprint(path: str | Path) -> dict:
    source = Path(path).resolve()
    stat = source.stat()
    return {
        "path": source.as_posix(),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
    }


def _index_metadata(
    encoder: EmbeddingEncoder, data_type: str, source_path: str | Path | None,
    source_paths: Mapping[str, str | Path] | None, record_schema_version: str | None,
    document_templates: Mapping[str, str] | None, domain_id: str | None,
) -> dict:
    if data_type not in {"corpus", "qa", "knowledge"}:
        raise ValueError("data_type must be corpus, qa, or knowledge")
    if data_type == "knowledge":
        if source_path is not None or not source_paths or any(
            not isinstance(kind, str) or not kind.strip() for kind in source_paths
        ):
            raise ValueError("knowledge indexes require named source_paths")
        if not record_schema_version or not document_templates or set(document_templates) != set(source_paths):
            raise ValueError("knowledge indexes require record and per-source document template versions")
        if not isinstance(domain_id, str) or not domain_id.strip():
            raise ValueError("knowledge indexes require a non-empty domain_id")
        sources = {
            "sources": [
                {"source_kind": kind, **source_fingerprint(path)} for kind, path in sorted(source_paths.items())
            ],
            "record_schema_version": record_schema_version,
            "document_templates": dict(document_templates),
            "domain_id": domain_id.strip(),
        }
    else:
        if source_path is None or source_paths is not None:
            raise ValueError("single-source indexes require source_path")
        if domain_id is not None:
            raise ValueError("single-source indexes do not accept domain_id")
        sources = {"source": source_fingerprint(source_path)}
    return {
        "format_version": INDEX_FORMAT_VERSION,
        "data_type": data_type,
        "model_id": encoder.model_id,
        "revision": encoder.revision,
        "dtype": "float32",
        "normalization": NORMALIZATION,
        "similarity": SIMILARITY,
        "template_version": encoder.template_version,
        "encoding_config": dict(getattr(encoder, "encoding_config", {})),
        "precision": encoder.precision,
        **sources,
    }


@dataclass(frozen=True)
class IndexHit:
    record: dict
    score: float
    rank: int


class ExactVectorIndex:
    def __init__(self, vectors: NDArray[np.floating], records: Sequence[Mapping], manifest: Mapping) -> None:
        matrix = np.asarray(vectors, dtype=np.float32)
        if matrix.ndim != 2 or matrix.shape[0] != len(records) or matrix.shape[1] < 1:
            raise ValueError("vectors and records have incompatible shapes")
        if not np.isfinite(matrix).all():
            raise ValueError("index vectors contain NaN or infinite values")
        if matrix.shape[0] and not np.allclose(np.linalg.norm(matrix, axis=1), 1.0, atol=1e-5):
            raise ValueError("index vectors must be L2-normalized")
        self.vectors = np.ascontiguousarray(matrix, dtype=np.float32)
        self.records = tuple(dict(record) for record in records)
        self.manifest = dict(manifest)
        self.version = hashlib.sha256(
            json.dumps(self.manifest, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()[:20]

    @classmethod
    def build(
        cls,
        *,
        records: Sequence[Mapping],
        document_texts: Sequence[str],
        encoder: EmbeddingEncoder,
        data_type: str,
        source_path: str | Path | None = None,
        source_paths: Mapping[str, str | Path] | None = None,
        record_schema_version: str | None = None,
        document_templates: Mapping[str, str] | None = None,
        domain_id: str | None = None,
        precision: str | None = None,
    ) -> ExactVectorIndex:
        metadata = _index_metadata(
            encoder, data_type, source_path, source_paths, record_schema_version, document_templates, domain_id,
        )
        if len(records) != len(document_texts) or not records:
            raise ValueError("records and document_texts must have the same non-zero length")
        vectors = l2_normalize(encoder.encode_documents(document_texts))
        if vectors.shape[0] != len(records):
            raise ValueError("encoder returned the wrong number of vectors")
        dimension = int(vectors.shape[1])
        if encoder.dimension not in {0, dimension}:
            raise ValueError("encoder dimension does not match encoded vectors")
        manifest = {
            **metadata,
            "dimension": dimension,
            "precision": precision or encoder.precision,
            "record_count": len(records),
            "built_at": datetime.now(UTC).isoformat(),
        }
        return cls(vectors, records, manifest)

    def save(self, directory: str | Path) -> None:
        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        np.save(target / "vectors.npy", self.vectors, allow_pickle=False)
        with (target / "records.jsonl").open("w", encoding="utf-8", newline="\n") as stream:
            for record in self.records:
                stream.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        (target / "manifest.json").write_text(
            json.dumps(self.manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

    @classmethod
    def load(
        cls,
        directory: str | Path,
        *,
        encoder: EmbeddingEncoder,
        data_type: str,
        source_path: str | Path | None = None,
        source_paths: Mapping[str, str | Path] | None = None,
        record_schema_version: str | None = None,
        document_templates: Mapping[str, str] | None = None,
        domain_id: str | None = None,
    ) -> ExactVectorIndex:
        target = Path(directory)
        try:
            manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
            vectors = np.load(target / "vectors.npy", allow_pickle=False)
            record_lines = (target / "records.jsonl").read_text(encoding="utf-8").splitlines()
            records = [json.loads(line) for line in record_lines if line]
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid or incomplete vector index: {target}") from exc
        if not isinstance(manifest, dict) or any(not isinstance(record, dict) for record in records):
            raise ValueError(f"invalid vector index metadata or records: {target}")
        expected = _index_metadata(
            encoder, data_type, source_path, source_paths, record_schema_version, document_templates, domain_id,
        )
        mismatches = [name for name, value in expected.items() if manifest.get(name) != value]
        if encoder.dimension and manifest.get("dimension") != encoder.dimension:
            mismatches.append("dimension")
        if manifest.get("record_count") != len(records):
            mismatches.append("record_count")
        if np.asarray(vectors).ndim != 2 or manifest.get("dimension") != np.asarray(vectors).shape[1]:
            mismatches.append("vectors")
        if mismatches:
            raise ValueError(f"stale or incompatible vector index ({', '.join(sorted(set(mismatches)))}); rebuild it")
        return cls(vectors, records, manifest)

    def search_vectors(self, queries: NDArray[np.floating], *, limit: int) -> list[IndexHit]:
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be a positive integer")
        matrix = l2_normalize(queries)
        if matrix.shape[1] != self.vectors.shape[1]:
            raise ValueError("query and index dimensions differ")
        if not self.records:
            return []
        # Each path remains visible: a document's score is its best similarity to
        # the original question or optional semantic enhancement.
        scores = np.max(matrix @ self.vectors.T, axis=0)
        def stable_id(index: int) -> str:
            record = self.records[index]
            return str(record.get("id", record.get("chunk_id", index)))

        order = sorted(range(len(scores)), key=lambda i: (-float(scores[i]), stable_id(i)))
        return [IndexHit(dict(self.records[i]), float(scores[i]), rank) for rank, i in enumerate(order[:limit], 1)]

    def search_texts(self, texts: Sequence[str], *, encoder: EmbeddingEncoder, limit: int) -> list[IndexHit]:
        if not texts:
            raise ValueError("at least one query text is required")
        return self.search_vectors(encoder.encode_queries(texts), limit=limit)
