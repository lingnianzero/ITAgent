"""Embedding interfaces and the optional local BGE-M3 implementation."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

import numpy as np
from numpy.typing import NDArray

FloatMatrix = NDArray[np.float32]


def _positive_int(value: str, name: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if parsed < 1:
        raise ValueError(f"{name} must be positive")
    return parsed


def l2_normalize(vectors: NDArray[np.floating]) -> FloatMatrix:
    """Return a finite, two-dimensional, float32 L2-normalized matrix."""
    matrix = np.asarray(vectors, dtype=np.float32)
    if matrix.ndim != 2 or matrix.shape[1] < 1:
        raise ValueError("embedding output must be a non-empty two-dimensional matrix")
    if not np.isfinite(matrix).all():
        raise ValueError("embedding output contains NaN or infinite values")
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    if np.any(norms == 0):
        raise ValueError("embedding output contains a zero vector")
    return np.ascontiguousarray(matrix / norms, dtype=np.float32)


@runtime_checkable
class EmbeddingEncoder(Protocol):
    model_id: str
    revision: str | None
    dimension: int
    template_version: str
    precision: str

    def encode_queries(self, texts: Sequence[str]) -> FloatMatrix: ...

    def encode_documents(self, texts: Sequence[str]) -> FloatMatrix: ...


@dataclass(frozen=True)
class BgeM3Config:
    model_id: str = "BAAI/bge-m3"
    model_path: str | None = None
    revision: str | None = None
    device: str = "cuda"
    batch_size: int = 4
    max_length: int = 512
    use_fp16: bool = True
    cache_dir: str | None = None
    query_prefix: str = ""
    document_prefix: str = ""

    @classmethod
    def from_env(cls) -> BgeM3Config:
        device = os.getenv("BGE_M3_DEVICE", "cuda").strip().lower()
        if device not in {"cuda", "cpu"} and not device.startswith("cuda:"):
            raise ValueError("BGE_M3_DEVICE must be cpu, cuda, or cuda:<index>")
        fp16_value = os.getenv("BGE_M3_USE_FP16", "true").strip().lower()
        if fp16_value not in {"true", "false", "1", "0"}:
            raise ValueError("BGE_M3_USE_FP16 must be true or false")
        return cls(
            model_id=os.getenv("BGE_M3_MODEL", "BAAI/bge-m3").strip(),
            model_path=os.getenv("BGE_M3_MODEL_PATH") or None,
            revision=os.getenv("BGE_M3_REVISION") or None,
            device=device,
            batch_size=_positive_int(os.getenv("BGE_M3_BATCH_SIZE", "4"), "BGE_M3_BATCH_SIZE"),
            max_length=_positive_int(os.getenv("BGE_M3_MAX_LENGTH", "512"), "BGE_M3_MAX_LENGTH"),
            use_fp16=fp16_value in {"true", "1"} and device != "cpu",
            cache_dir=os.getenv("BGE_M3_CACHE_DIR") or None,
            query_prefix=os.getenv("BGE_M3_QUERY_PREFIX", ""),
            document_prefix=os.getenv("BGE_M3_DOCUMENT_PREFIX", ""),
        )


class BgeM3EmbeddingEncoder:
    """Dense BGE-M3 encoder backed by FlagEmbedding.

    BGE-M3 normally uses no instruction prefix. Separate query/document methods are
    retained so a deployment can configure different prefixes without changing the
    index API. Importing this module never imports torch or loads model weights.
    """

    template_version = "bge-m3-dense-v1"

    def __init__(self, config: BgeM3Config | None = None) -> None:
        self.config = config or BgeM3Config.from_env()
        if not self.config.model_id:
            raise ValueError("BGE-M3 model ID/path must not be empty")
        try:
            from FlagEmbedding import BGEM3FlagModel
        except ImportError as exc:
            raise RuntimeError(
                "BGE-M3 dependencies are unavailable; run `uv sync --extra embedding --group dev`"
            ) from exc
        kwargs: dict[str, object] = {
            "use_fp16": self.config.use_fp16,
            "devices": self.config.device,
            "normalize_embeddings": True,
        }
        if self.config.cache_dir:
            kwargs["cache_dir"] = self.config.cache_dir
        if self.config.revision:
            kwargs["revision"] = self.config.revision
        try:
            self._model = BGEM3FlagModel(self.config.model_path or self.config.model_id, **kwargs)
        except Exception as exc:
            raise RuntimeError(
                "BGE-M3 could not be loaded from the configured cache/path; check model availability, "
                "revision, device, and network access"
            ) from exc
        self.model_id = self.config.model_id
        self.revision = self.config.revision
        self.dimension = 1024
        self.precision = "float16" if self.config.use_fp16 else "float32"

    @property
    def encoding_config(self) -> dict:
        return {
            "max_length": self.config.max_length,
            "query_prefix": self.config.query_prefix,
            "document_prefix": self.config.document_prefix,
        }

    def _encode(self, texts: Sequence[str], prefix: str) -> FloatMatrix:
        if isinstance(texts, str | bytes) or any(not isinstance(t, str) or not t.strip() for t in texts):
            raise ValueError("embedding texts must be a sequence of non-empty strings")
        if not texts:
            return np.empty((0, self.dimension), dtype=np.float32)
        prepared = [prefix + text for text in texts]
        try:
            output = self._model.encode(
                prepared,
                batch_size=self.config.batch_size,
                max_length=self.config.max_length,
                return_dense=True,
                return_sparse=False,
                return_colbert_vecs=False,
            )
            dense = output["dense_vecs"] if isinstance(output, Mapping) else output
            matrix = l2_normalize(dense)
        except Exception as exc:
            raise RuntimeError(
                "BGE-M3 encoding failed; reduce BGE_M3_BATCH_SIZE/BGE_M3_MAX_LENGTH or select "
                "BGE_M3_DEVICE=cpu explicitly"
            ) from exc
        if self.dimension and matrix.shape[1] != self.dimension:
            raise RuntimeError("BGE-M3 returned inconsistent embedding dimensions")
        self.dimension = int(matrix.shape[1])
        return matrix

    def encode_queries(self, texts: Sequence[str]) -> FloatMatrix:
        return self._encode(texts, self.config.query_prefix)

    def encode_documents(self, texts: Sequence[str]) -> FloatMatrix:
        return self._encode(texts, self.config.document_prefix)


class FakeEmbeddingEncoder:
    """Deterministic injectable test encoder; never used as a production fallback."""

    template_version = "fake-test-v1"

    def __init__(self, vectors: Mapping[str, Sequence[float]] | None = None, *, dimension: int = 8) -> None:
        if dimension < 1:
            raise ValueError("dimension must be positive")
        self.model_id = "test/fake-embedding"
        self.revision = "test"
        self.dimension = dimension
        self.precision = "float32"
        self._vectors = dict(vectors or {})
        for key, vector in self._vectors.items():
            if not isinstance(key, str) or len(vector) != dimension:
                raise ValueError("fake vectors must use string keys and the configured dimension")

    def _vector(self, text: str) -> NDArray[np.float32]:
        if text in self._vectors:
            return np.asarray(self._vectors[text], dtype=np.float32)
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        values = np.frombuffer(digest, dtype=np.uint8)[: self.dimension].astype(np.float32) - 127.5
        if not np.any(values):
            values[0] = 1
        return values

    def _encode(self, texts: Sequence[str]) -> FloatMatrix:
        if isinstance(texts, str | bytes) or any(not isinstance(t, str) or not t.strip() for t in texts):
            raise ValueError("embedding texts must be a sequence of non-empty strings")
        if not texts:
            return np.empty((0, self.dimension), dtype=np.float32)
        return l2_normalize(np.stack([self._vector(text) for text in texts]))

    def encode_queries(self, texts: Sequence[str]) -> FloatMatrix:
        return self._encode(texts)

    def encode_documents(self, texts: Sequence[str]) -> FloatMatrix:
        return self._encode(texts)
