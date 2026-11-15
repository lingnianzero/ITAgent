import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from demo import hybrid_cli
from embedding_encoder import FakeEmbeddingEncoder
from knowledge_adapter import build_vector_index
from tomato_adapter import TomatoAdapter


class RecordingEncoder(FakeEmbeddingEncoder):
    def __init__(self):
        super().__init__()
        self.query_batches = []

    def encode_queries(self, texts):
        self.query_batches.append(list(texts))
        return super().encode_queries(texts)


class HybridCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.corpus = self.root / "corpus.jsonl"
        self.qa = self.root / "qa.jsonl"
        self.index = self.root / "index"
        self.request_file = self.root / "request.json"
        self.corpus.write_text(json.dumps({
            "chunk_id": "same", "title": "Leaf mold", "text": "Use ventilation.",
            "source": "fixture://corpus",
        }) + "\n", encoding="utf-8")
        self.qa.write_text(json.dumps({
            "id": "same", "question": "How to manage leaf mold?",
            "reference_answer": "Improve ventilation.", "evidence": "Ventilation lowers humidity.",
            "entities": ["leaf mold"], "question_type": "management", "source": "fixture://qa",
        }) + "\n", encoding="utf-8")
        self.request = {
            "schema_version": "3.0", "question": "How to manage leaf mold?",
            "entities": [{
                "mention": "leaf mold", "canonical_name": "leaf mold",
                "entity_type": "DISEASE", "confidence": 0.9,
            }],
            "intent": "CONTROL", "graph_query": {
                "relation_groups": ["CONTROL"], "direction": "outgoing", "max_hops": 1,
            },
            "semantic_query": "leaf mold ventilation",
        }
        self.request_file.write_text(json.dumps(self.request), encoding="utf-8")
        graph_file = self.root / "graph.tsv"
        graph_file.write_text(
            "subject\tpredicate\tobject\tgroup\n"
            "leaf mold\ttreated by\tventilation\tCONTROL\n", encoding="utf-8",
        )
        self.graph = TomatoAdapter(graph_file)

    def invoke(self, args):
        output = io.StringIO()
        with redirect_stdout(output):
            hybrid_cli([str(arg) for arg in args])
        return json.loads(output.getvalue())

    def vector_args(self):
        return [
            "hybrid", "--request-file", self.request_file, "--vector-index", self.index,
            "--corpus-source", self.corpus, "--qa-source", self.qa,
        ]

    def build(self, encoder=None):
        build_vector_index(
            self.index, encoder=encoder or FakeEmbeddingEncoder(),
            corpus_source=self.corpus, qa_source=self.qa,
        )

    def test_unified_build_and_retrieval_share_one_query_batch(self):
        encoder = RecordingEncoder()
        with patch("demo.BgeM3EmbeddingEncoder", return_value=encoder):
            built = self.invoke([
                "build-vector-index", "--corpus-source", self.corpus,
                "--qa-source", self.qa, "--index", self.index,
            ])
            result = self.invoke([*self.vector_args(), "--no-graph"])
        self.assertEqual(built["manifest"]["data_type"], "knowledge")
        self.assertEqual(built["manifest"]["record_count"], 2)
        self.assertEqual(built["skipped_records"], 0)
        self.assertEqual(result["schema_version"], "4.0")
        self.assertEqual(set(result["diagnostics"]) - {"total"}, {"graph", "vector"})
        self.assertEqual(result["diagnostics"]["vector"]["status"], "searched")
        self.assertEqual({item["source_kind"] for item in result["evidence"]}, {"corpus", "qa"})
        self.assertEqual(encoder.query_batches, [[self.request["question"], self.request["semantic_query"]]])

    def test_single_source_build_and_retrieval_are_supported(self):
        for source_kind, source in (("corpus", self.corpus), ("qa", self.qa)):
            with self.subTest(source_kind=source_kind), patch(
                "demo.BgeM3EmbeddingEncoder", side_effect=FakeEmbeddingEncoder,
            ):
                built = self.invoke([
                    "build-vector-index", f"--{source_kind}-source", source, "--index", self.index,
                ])
                result = self.invoke([
                    "hybrid", "--request-file", self.request_file, "--no-graph",
                    "--vector-index", self.index, f"--{source_kind}-source", source,
                ])
                self.assertEqual(built["manifest"]["record_count"], 1)
                self.assertEqual({item["source_kind"] for item in result["evidence"]}, {source_kind})

    def test_build_reports_skipped_qa_records(self):
        self.qa.write_text(self.qa.read_text(encoding="utf-8") + "{}\n", encoding="utf-8")
        with patch("demo.BgeM3EmbeddingEncoder", side_effect=FakeEmbeddingEncoder):
            built = self.invoke([
                "build-vector-index", "--corpus-source", self.corpus, "--qa-source", self.qa,
                "--index", self.index, "--skip-invalid",
            ])
        self.assertEqual(built["manifest"]["record_count"], 2)
        self.assertEqual(built["skipped_records"], 1)

    def test_model_initialization_failure_keeps_graph_and_hides_error_message(self):
        with patch("demo.BgeM3EmbeddingEncoder", side_effect=RuntimeError("secret-model-location")), patch(
            "demo.TomatoAdapter", return_value=self.graph,
        ):
            result = self.invoke(self.vector_args())
        self.assertEqual(result["diagnostics"]["vector"]["status"], "error")
        self.assertEqual({item["source_kind"] for item in result["evidence"]}, {"graph"})
        self.assertNotIn("secret-model-location", json.dumps(result))

    def test_missing_index_keeps_graph(self):
        with patch("demo.BgeM3EmbeddingEncoder", side_effect=FakeEmbeddingEncoder), patch(
            "demo.TomatoAdapter", return_value=self.graph,
        ):
            result = self.invoke(self.vector_args())
        self.assertEqual(result["diagnostics"]["vector"]["status"], "error")
        self.assertEqual({item["source_kind"] for item in result["evidence"]}, {"graph"})

    def test_graph_initialization_failure_keeps_vectors_and_hides_error_message(self):
        self.build()
        with patch("demo.BgeM3EmbeddingEncoder", side_effect=FakeEmbeddingEncoder), patch(
            "demo.TomatoAdapter", side_effect=OSError("secret-graph-location"),
        ):
            result = self.invoke(self.vector_args())
        self.assertEqual(result["diagnostics"]["graph"]["status"], "error")
        self.assertEqual({item["source_kind"] for item in result["evidence"]}, {"corpus", "qa"})
        self.assertNotIn("secret-graph-location", json.dumps(result))

    def test_graph_schema_loading_failure_keeps_vectors_and_hides_error_message(self):
        self.build()
        with patch("demo.BgeM3EmbeddingEncoder", side_effect=FakeEmbeddingEncoder), patch(
            "demo.TomatoAdapter", return_value=self.graph,
        ), patch.object(self.graph, "get_schema", side_effect=RuntimeError("secret-schema-location")):
            result = self.invoke(self.vector_args())
        self.assertEqual(result["diagnostics"]["graph"]["status"], "error")
        self.assertEqual({item["source_kind"] for item in result["evidence"]}, {"corpus", "qa"})
        self.assertNotIn("secret-schema-location", json.dumps(result))

    def test_unconfigured_vector_is_disabled_without_model_loading(self):
        with patch("demo.BgeM3EmbeddingEncoder") as encoder, patch("demo.TomatoAdapter", return_value=self.graph):
            result = self.invoke(["hybrid", "--request-file", self.request_file])
        encoder.assert_not_called()
        self.assertEqual(result["diagnostics"]["vector"]["status"], "disabled")
        self.assertEqual({item["source_kind"] for item in result["evidence"]}, {"graph"})

    def test_invalid_options_fail_before_model_loading(self):
        base = ["hybrid", "--request-file", self.request_file]
        cases = [
            ["build-vector-index", "--index", self.index],
            ["build-vector-index", "--index", self.index, "--qa-source", self.root / "missing.jsonl"],
            ["build-vector-index", "--index", self.index, "--corpus-source", self.qa, "--qa-source", self.qa],
            [*base, "--vector-index", self.index],
            [*base, "--corpus-source", self.corpus],
            [*self.vector_args(), "--context-chars", "511"],
            [*base, "--qa-index", self.index, "--qa-source", self.qa],
        ]
        for args in cases:
            with self.subTest(args=args), patch("demo.BgeM3EmbeddingEncoder") as encoder, redirect_stderr(
                io.StringIO(),
            ), self.assertRaises(SystemExit) as raised:
                self.invoke(args)
            self.assertEqual(raised.exception.code, 2)
            encoder.assert_not_called()

    def test_invalid_request_fails_before_any_route_initializes(self):
        self.request_file.write_text(json.dumps({**self.request, "schema_version": "2.0"}), encoding="utf-8")
        with patch("demo.BgeM3EmbeddingEncoder") as encoder, patch("demo.TomatoAdapter") as graph, redirect_stderr(
            io.StringIO(),
        ), self.assertRaises(SystemExit):
            self.invoke(self.vector_args())
        encoder.assert_not_called()
        graph.assert_not_called()

    def test_invalid_graph_schema_fails_before_model_loading(self):
        self.request["graph_query"]["relation_groups"] = ["UNKNOWN"]
        self.request_file.write_text(json.dumps(self.request), encoding="utf-8")
        with patch("demo.BgeM3EmbeddingEncoder") as encoder, patch(
            "demo.TomatoAdapter", return_value=self.graph,
        ), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.invoke(self.vector_args())
        encoder.assert_not_called()

    def test_index_sources_must_match_build_sources(self):
        self.build()
        with patch("demo.BgeM3EmbeddingEncoder", side_effect=FakeEmbeddingEncoder), patch(
            "demo.TomatoAdapter", return_value=self.graph,
        ):
            result = self.invoke([
                "hybrid", "--request-file", self.request_file, "--vector-index", self.index,
                "--qa-source", self.qa,
            ])
        self.assertEqual(result["diagnostics"]["vector"]["status"], "error")
        self.assertEqual({item["source_kind"] for item in result["evidence"]}, {"graph"})


if __name__ == "__main__":
    unittest.main()
