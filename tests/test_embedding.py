import json
from pathlib import Path

import pytest

from it_helpdesk.config import Settings, project_root
from it_helpdesk.embedding import model_fingerprint
from it_helpdesk.mcp_client import MCPTools
from it_helpdesk.retrieval import KnowledgeService, build_index
from it_helpdesk.retrieval_eval import evaluate


def test_model_identity_tracks_weights_and_tokenizer_not_location(tmp_path):
    import shutil

    model = tmp_path / "model"
    model.mkdir()
    for name in ("config.json", "model.safetensors", "tokenizer_config.json", "vocab.txt"):
        (model / name).write_text(name)
    original = model_fingerprint(model)
    copy = tmp_path / "copy"
    shutil.copytree(model, copy)
    assert model_fingerprint(copy) == original
    (copy / "vocab.txt").write_text("different tokens")
    assert model_fingerprint(copy) != original
    (copy / "vocab.txt").unlink()
    with pytest.raises(ValueError, match="missing vocab"):
        model_fingerprint(copy)


def test_knowledge_child_gets_exact_encoder_settings_without_credentials(settings, monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_API_KEY", "must-not-forward")
    settings.embedding_backend = "bge-small-cpu"
    settings.embedding_model_path = tmp_path / "model"
    settings.embedding_max_length = 256
    settings.embedding_cpu_threads = 1
    settings.flow_max_response_chars = 25000
    child_env = MCPTools(settings, "alice").child_environment()
    assert "LLM_API_KEY" not in child_env
    child = Settings(_env_file=None, **{k.lower(): v for k, v in child_env.items()})
    assert child.embedding_backend == settings.embedding_backend
    assert child.embedding_model_path == settings.embedding_model_path.resolve()
    assert child.embedding_max_length == 256
    assert child.embedding_cpu_threads == 1
    assert child.flow_max_response_chars == 25000


def test_build_does_not_load_model_twice(settings, monkeypatch):
    from embedding_encoder import FakeEmbeddingEncoder

    calls = []

    def encoder(_settings):
        calls.append(True)
        return FakeEmbeddingEncoder()

    monkeypatch.setattr("it_helpdesk.retrieval.encoder_for", encoder)
    build_index(settings)
    assert len(calls) == 1
    assert KnowledgeService(settings).manifest["encoder"]["dimension"] == 8


def test_fake_evaluation_never_reports_semantic_acceptance(settings):
    cases = project_root() / "data/evaluation/retrieval.jsonl"
    assert evaluate(settings, cases)["status"] == "pending"
    build_index(settings)
    result = evaluate(settings, cases, allow_fake=True)
    assert result["status"] == "contract_only"
    assert len(result["cases"]) == 12
    assert all(m["scope_violations"] == 0 for m in result["metrics"].values())


def test_eval_labels_cannot_silently_go_stale(settings, tmp_path):
    build_index(settings)
    path = tmp_path / "cases.jsonl"
    path.write_text(
        json.dumps({"id": "bad", "split": "dev", "query": "test", "expected_flow_ids": ["missing-unit"]})
    )
    with pytest.raises(ValueError, match="Unknown/withdrawn"):
        evaluate(settings, path, allow_fake=True)


def test_local_model_required_no_fake_fallback(settings):
    from it_helpdesk.retrieval import encoder_for

    settings.embedding_backend = "bge-small-cpu"
    with pytest.raises(ValueError, match="EMBEDDING_MODEL_PATH"):
        encoder_for(settings)


def test_prepare_defaults_to_fixed_revision_and_only_downloads_model_files(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    from it_helpdesk.embedding import MODEL_FILES, MODEL_REVISION, prepare_model

    snapshot = tmp_path / MODEL_REVISION
    snapshot.mkdir()
    for name in MODEL_FILES:
        (snapshot / name).write_text(name)
    calls = []

    def download(**kwargs):
        calls.append(kwargs)
        return str(snapshot)

    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(snapshot_download=download))
    result = prepare_model(tmp_path)
    assert calls[0]["revision"] == MODEL_REVISION
    assert calls[0]["allow_patterns"] == list(MODEL_FILES)
    assert result["resolved_revision"] == MODEL_REVISION
    assert result["model_sha256"] == model_fingerprint(snapshot)


@pytest.mark.parametrize("max_length,threads", [(513, 2), (31, 2), (512, 0), (512, 17)])
def test_invalid_encoding_limits_rejected_before_loading_weights(tmp_path, max_length, threads):
    from it_helpdesk.embedding import BgeSmallCpuEncoder

    with pytest.raises(ValueError, match="max_length"):
        BgeSmallCpuEncoder(tmp_path, max_length=max_length, threads=threads)


@pytest.mark.skipif(
    not __import__("os").environ.get("ITAGENT_TEST_EMBEDDING_MODEL"),
    reason="Explicit local real model required; never download in tests",
)
def test_real_cpu_model_retrieval_acceptance(settings):
    import os

    import numpy as np

    settings.embedding_backend = "bge-small-cpu"
    settings.embedding_model_path = Path(os.environ["ITAGENT_TEST_EMBEDDING_MODEL"])
    build_index(settings)
    result = evaluate(settings, project_root() / "data/evaluation/retrieval.jsonl")
    assert result["status"] == "passed", result
    mixed = evaluate(settings, project_root() / "data/evaluation/retrieval.jsonl", without_product=True)
    assert mixed["status"] == "passed", mixed
    assert all("product" not in case["filters"] for case in mixed["cases"])
    knowledge = KnowledgeService(settings)
    encoder = knowledge.encoder
    assert next(encoder._model.parameters()).device.type == "cpu"
    vectors = encoder.encode_queries(iter(["手机更换后无法完成第二步验证", "账号密码输入错误太多次"]))
    assert vectors.shape == (2, 512) and vectors.dtype == np.float32
    np.testing.assert_allclose(np.linalg.norm(vectors, axis=1), 1, atol=1e-5)
    assert encoder.encode_documents([]).shape == (0, 512)
    with pytest.raises(ValueError, match="nonempty"):
        encoder.encode_queries("不能将单个字符串视为多个输入")
    with pytest.raises(ValueError, match="token budget"):
        encoder.encode_documents(["测试" * 600])
    assert encoder.stats["truncated_documents"] == 0
    rows = knowledge.vector.index.records
    assert all(r["metadata"]["text"] in r["retrieval_text"] for r in rows)
    assert all(encoder.count_tokens(r["retrieval_text"]) <= 512 for r in rows)
    refined = [r for r in rows if r["metadata"]["token_refined"]]
    assert refined
    for r in refined:
        assert r["id"] in r["metadata"]["flow_evidence_ids"]
        assert r["metadata"]["original_piece_id"]
        assert r["metadata"]["source_lines"]

    settings.embedding_max_length = 256
    with pytest.raises(ValueError, match="incompatible"):
        KnowledgeService(settings)
