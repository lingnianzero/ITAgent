import json

from typer.testing import CliRunner

from it_helpdesk.config import project_root
from it_helpdesk.retrieval import FilteredVector, build_index
from it_helpdesk.retrieval_eval import evaluate


def test_without_product_preserves_environment_and_keeps_labels_out_of_search(settings, monkeypatch):
    build_index(settings)
    calls = []
    original = FilteredVector.search

    def search(self, question, **kwargs):
        calls.append((question, dict(self.filters)))
        return original(self, question, **kwargs)

    monkeypatch.setattr(FilteredVector, "search", search)
    path = project_root() / "data/evaluation/retrieval.jsonl"
    source = [json.loads(line) for line in path.read_text().splitlines()]
    report = evaluate(settings, path, allow_fake=True, without_product=True)
    assert report["status"] == "contract_only"
    assert report["filter_mode"] == "without_product"
    assert len(calls) == 24
    for i, (case, result) in enumerate(zip(source, report["cases"], strict=True)):
        effective = {k: v for k, v in case["filters"].items() if k != "product"}
        assert calls[2 * i] == (case["query"], effective)
        assert calls[2 * i + 1] == (case["query"], case["filters"])
        assert result["filters"] == effective
        assert result["provided_filters"] == case["filters"]
        assert result["scope_violations"] == 0
        assert "provided_filter_rank" in result
        assert len(result["ranked_products"]) == len(result["ranked_flow_ids"])
        assert result["top1_product_match"] == (result["ranked_products"][0] in result["expected_products"])
    assert json.loads(path.read_text().splitlines()[0]) == source[0]


def test_mixed_cli_writes_requested_report_and_never_accepts_fake_as_semantic_pass(settings, monkeypatch):
    from it_helpdesk.cli import app

    build_index(settings)
    monkeypatch.setenv("APP_DATA_DIR", str(settings.app_data_dir))
    monkeypatch.setenv("EMBEDDING_BACKEND", "fake")
    target = settings.app_data_dir / "mixed.json"
    result = CliRunner().invoke(
        app,
        [
            "retrieval-eval",
            "--without-product",
            "--allow-fake",
            "--report",
            str(target),
        ],
    )
    assert result.exit_code == 0, result.output
    report = json.loads(target.read_text())
    assert report["filter_mode"] == "without_product"
    assert report["status"] == "contract_only"
    assert all("product" not in c["filters"] for c in report["cases"])
