"""Optional, local-only Chinese BGE small encoder; no downloads during inference."""

import hashlib
import json
from pathlib import Path

import numpy as np
from embedding_encoder import l2_normalize

MODEL_ID = "BAAI/bge-small-zh-v1.5"
MODEL_REVISION = "7999e1d3359715c523056ef9478215996d62a620"
MODEL_FILES = (
    "config.json",
    "model.safetensors",
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "vocab.txt",
)
QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："


def model_fingerprint(directory: Path) -> str:
    """Identify actual weights and tokenizer bytes, independent of directory and mtime."""
    for name in ("config.json", "model.safetensors", "tokenizer_config.json", "vocab.txt"):
        if not (directory / name).is_file():
            raise ValueError(f"Incomplete local embedding model: missing {name}")
    hashes = {}
    for name in MODEL_FILES:
        path = directory / name
        if path.is_file():
            with path.open("rb") as stream:
                hashes[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()


def prepare_model(cache_dir: Path, revision: str = MODEL_REVISION) -> dict:
    """Explicit download step. snapshot_download resolves a branch to a commit snapshot."""
    try:
        from huggingface_hub import snapshot_download
    except ImportError as exc:
        raise RuntimeError("Install the optional CPU embedding dependencies; see docs/embedding.md") from exc
    directory = Path(
        snapshot_download(
            repo_id=MODEL_ID,
            revision=revision,
            cache_dir=str(cache_dir.resolve()),
            allow_patterns=list(MODEL_FILES),
        )
    ).resolve()
    return {
        "model_id": MODEL_ID,
        "resolved_revision": directory.name,
        "model_path": str(directory),
        "model_sha256": model_fingerprint(directory),
    }


class BgeSmallCpuEncoder:
    model_id = MODEL_ID
    dimension = 512
    template_version = "bge-small-zh-cls-v1"
    precision = "float32"

    def __init__(self, directory: Path | None, *, max_length: int = 512, threads: int = 2):
        if directory is None:
            raise ValueError("Set EMBEDDING_MODEL_PATH after helpdesk embedding-prepare")
        if not 32 <= max_length <= 512 or not 1 <= threads <= 16:
            raise ValueError("Expected max_length in [32, 512] and threads in [1, 16]")
        directory = Path(directory).resolve()
        self.revision = "sha256:" + model_fingerprint(directory)
        config = json.loads((directory / "config.json").read_text(encoding="utf-8"))
        if config.get("model_type") != "bert" or config.get("hidden_size") != self.dimension:
            raise ValueError(f"Expected the {MODEL_ID} BERT/512 model")
        try:
            import torch
            from transformers import AutoModel, AutoTokenizer
        except ImportError as exc:
            raise RuntimeError(
                "Install the optional CPU embedding dependencies; see docs/embedding.md"
            ) from exc
        torch.set_num_threads(threads)
        self._torch = torch
        self._tokenizer = AutoTokenizer.from_pretrained(
            str(directory), local_files_only=True, trust_remote_code=False
        )
        self._model = (
            AutoModel.from_pretrained(
                str(directory), local_files_only=True, trust_remote_code=False, use_safetensors=True
            )
            .to(device="cpu", dtype=torch.float32)
            .eval()
        )
        self.max_length = max_length
        self.stats = {"queries": 0, "documents": 0, "truncated_queries": 0, "truncated_documents": 0}

    @property
    def encoding_config(self) -> dict:
        return {"max_length": self.max_length, "query_prefix": QUERY_PREFIX, "pooling": "cls"}

    def count_tokens(self, text: str) -> int:
        return len(self._tokenizer(text, truncation=False, verbose=False)["input_ids"])

    def _encode(self, texts, *, query: bool):
        if not isinstance(texts, str | bytes):
            texts = list(texts)
        if isinstance(texts, str | bytes) or any(not isinstance(t, str) or not t.strip() for t in texts):
            raise ValueError("Expected a sequence of nonempty embedding texts")
        if not texts:
            return np.empty((0, self.dimension), dtype=np.float32)
        vectors = []
        kind = "queries" if query else "documents"
        # Batch 1 bounds CPU memory for long Chinese manuals.
        for text in texts:
            prepared = QUERY_PREFIX + text if query else text
            tokens = self._tokenizer(prepared, truncation=False, verbose=False)["input_ids"]
            if not query and len(tokens) > self.max_length:
                raise ValueError(
                    "Document exceeds embedding token budget; rebuild with token-aware splitting"
                )
            self.stats[kind] += 1
            self.stats["truncated_" + kind] += len(tokens) > self.max_length
            inputs = self._tokenizer(
                prepared, truncation=True, max_length=self.max_length, return_tensors="pt"
            )
            with self._torch.inference_mode():
                output = self._model(**inputs).last_hidden_state[:, 0]
            vectors.append(output.cpu().numpy()[0])
        return l2_normalize(np.stack(vectors))

    def encode_queries(self, texts):
        return self._encode(texts, query=True)

    def encode_documents(self, texts):
        return self._encode(texts, query=False)
