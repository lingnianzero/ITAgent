import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from corpus_adapter import CorpusChunk, VectorCorpusRetriever, build_corpus_index
from embedding_encoder import BgeM3Config, FakeEmbeddingEncoder
from hybrid_retriever import HybridRetrievalConfig, HybridRetriever
from knowledge_adapter import KnowledgeHit, KnowledgeRecord, KnowledgeVectorRetriever, build_vector_index
from qa_adapter import QAPair, QAVectorRetriever, build_qa_index, load_qa_jsonl
from semantic_request import SemanticRetrievalRequest
from tomato_adapter import TomatoAdapter
from vector_index import ExactVectorIndex


def write_graph(path: Path) -> None:
    path.write_text(
        "subject\tpredicate\tobject\tgroup\n"
        "温水浸种\t防治\t叶霉病\tCONTROL\n"
        "叶霉病\t表现\t叶片发霉\tSYMPTOM\n"
        "脐腐病\t缺乏营养元素\t钙缺乏\tCAUSE\n",
        encoding="utf-8-sig",
    )


def request(**changes):
    value = {
        "schema_version": "3.0",
        "question": "番茄叶霉病怎样控制？",
        "entities": [{
            "mention": "叶霉病", "entity_type": "DISEASE",
            "canonical_name": "叶霉病", "confidence": 0.91,
        }],
        "intent": "CONTROL",
        "graph_query": {
            "relation_groups": ["CONTROL"], "predicates": [],
            "direction": "incoming", "max_hops": 1,
        },
        "semantic_query": "番茄 叶霉病 防治",
    }
    value.update(changes)
    return value


class RecordingEncoder(FakeEmbeddingEncoder):
    def __init__(self, vectors, *, dimension):
        super().__init__(vectors, dimension=dimension)
        self.query_batches = []

    def encode_queries(self, texts):
        self.query_batches.append(list(texts))
        return super().encode_queries(texts)


class StaticVectorRetriever:
    def __init__(self, hits):
        self.hits = hits
        self.calls = []

    def search(self, question, *, semantic_query="", limit=8):
        self.calls.append((question, semantic_query, limit))
        return self.hits


def corpus_hit(identifier="c", text="资料", *, score=0.5, is_mock=True):
    chunk = CorpusChunk(identifier, text, "fixture://corpus", is_mock=is_mock)
    return KnowledgeHit(KnowledgeRecord.from_corpus(chunk), score)


def qa_hit(identifier="q", evidence="原始证据", *, score=0.8, is_mock=False):
    pair = QAPair(identifier, "问题", "答案", evidence, (), "factual", "fixture://qa", is_mock=is_mock)
    return KnowledgeHit(KnowledgeRecord.from_qa(pair), score)


class SemanticRequestTests(unittest.TestCase):
    def test_bge_model_identity_is_separate_from_local_path(self):
        config = BgeM3Config(model_id="BAAI/bge-m3", model_path="D:/cache/snapshot")
        self.assertEqual(config.model_id, "BAAI/bge-m3")
        self.assertEqual(config.model_path, "D:/cache/snapshot")

    def test_valid_request_and_json_serialization(self):
        parsed = SemanticRetrievalRequest.from_json(json.dumps(request(), ensure_ascii=False))
        self.assertEqual(parsed.graph_query.direction, "incoming")
        self.assertEqual(parsed.to_dict()["schema_version"], "3.0")

    def test_unknown_fields_types_lengths_and_version_are_rejected(self):
        invalid = [
            {**request(), "extra": True},
            {**request(), "schema_version": "2.0"},
            {**request(), "question": ""},
            {**request(), "question": "x" * 2001},
            {**request(), "entities": "叶霉病"},
            {**request(), "graph_query": {**request()["graph_query"], "direction": "sideways"}},
            {**request(), "graph_query": {**request()["graph_query"], "max_hops": True}},
        ]
        for value in invalid:
            with self.subTest(value=str(value)[:100]), self.assertRaises((ValueError, TypeError)):
                SemanticRetrievalRequest.from_value(value)

    def test_mention_must_occur_in_original_question(self):
        value = request(entities=[{
            "mention": "灰霉病", "entity_type": "DISEASE",
            "canonical_name": "叶霉病", "confidence": 0.8,
        }])
        with self.assertRaisesRegex(ValueError, "mention"):
            SemanticRetrievalRequest.from_value(value)

    def test_unknown_graph_schema_values_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            graph_path = Path(directory) / "graph.tsv"
            write_graph(graph_path)
            vector = StaticVectorRetriever([corpus_hit()])
            retriever = HybridRetriever(graph=TomatoAdapter(graph_path), vector=vector)
            value = request(graph_query={**request()["graph_query"], "relation_groups": ["TYPO"]})
            with self.assertRaisesRegex(ValueError, "relation_groups"):
                retriever.retrieve(value)
            self.assertEqual(vector.calls, [])


class VectorIndexTests(unittest.TestCase):
    def test_exact_normalized_top_k_is_correct_and_stable(self):
        encoder = FakeEmbeddingEncoder({"a": [1, 0], "b": [0, 1], "q": [1, 0]}, dimension=2)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.jsonl"
            source.write_text("{}\n", encoding="utf-8")
            index = ExactVectorIndex.build(
                records=[{"id": "b"}, {"id": "a"}], document_texts=["b", "a"],
                encoder=encoder, source_path=source, data_type="corpus",
            )
            hits = index.search_texts(["q"], encoder=encoder, limit=2)
            self.assertEqual([hit.record["id"] for hit in hits], ["a", "b"])
            self.assertAlmostEqual(np.linalg.norm(index.vectors[0]), 1.0)

    def test_corpus_and_qa_indexes_save_load_and_search(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            corpus_source = root / "corpus.jsonl"
            corpus_source.write_text(json.dumps({
                "chunk_id": "c1", "title": "标题", "text": "叶霉病资料",
                "source": "fixture://c1", "domain": "番茄栽培", "is_mock": True,
            }, ensure_ascii=False) + "\n", encoding="utf-8")
            qa_source = root / "qa.jsonl"
            qa_source.write_text(json.dumps({
                "id": "q1", "question": "叶霉病如何管理", "reference_answer": "参考答案",
                "evidence": "原始证据", "entities": ["叶霉病"], "question_type": "management",
                "source": "fixture",
            }, ensure_ascii=False) + "\n", encoding="utf-8")
            vectors = {
                "标题\n叶霉病资料": [1, 0], "叶霉病如何管理\n叶霉病\nmanagement": [1, 0],
                "原始问题": [1, 0],
            }
            encoder = FakeEmbeddingEncoder(vectors, dimension=2)
            build_corpus_index(corpus_source, root / "corpus-index", encoder=encoder)
            build_qa_index(qa_source, root / "qa-index", encoder=encoder)
            corpus = VectorCorpusRetriever.load(root / "corpus-index", encoder=encoder, source_path=corpus_source)
            qa = QAVectorRetriever.load(root / "qa-index", encoder=encoder, source_path=qa_source)
            self.assertEqual(corpus.search("原始问题")[0].chunk.chunk_id, "c1")
            self.assertEqual(qa.search("原始问题")[0].pair.id, "q1")
            self.assertEqual(qa.search("原始问题")[0].pair.reference_answer, "参考答案")

    def test_manifest_rejects_source_model_and_template_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "corpus.jsonl"
            source.write_text(json.dumps({
                "chunk_id": "c1", "title": "", "text": "资料", "source": "fixture",
                "domain": "番茄栽培", "is_mock": True,
            }, ensure_ascii=False) + "\n", encoding="utf-8")
            encoder = FakeEmbeddingEncoder({"资料": [1, 0]}, dimension=2)
            build_corpus_index(source, root / "index", encoder=encoder)
            source.write_text(source.read_text(encoding="utf-8") + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "stale"):
                VectorCorpusRetriever.load(root / "index", encoder=encoder, source_path=source)
            source.write_text(source.read_text(encoding="utf-8").rstrip() + "\n", encoding="utf-8")
            other = FakeEmbeddingEncoder(dimension=2)
            other.model_id = "test/other"
            with self.assertRaisesRegex(ValueError, "incompatible"):
                VectorCorpusRetriever.load(root / "index", encoder=other, source_path=source)

    def test_original_question_and_enhancement_are_encoded_once_for_both_record_types(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            corpus_source = root / "corpus.jsonl"
            corpus_source.write_text(json.dumps({
                "chunk_id": "c", "title": "T", "text": "X", "source": "s",
                "domain": "番茄栽培", "is_mock": True,
            }, ensure_ascii=False) + "\n", encoding="utf-8")
            qa_source = root / "qa.jsonl"
            qa_source.write_text(json.dumps({
                "id": "q", "question": "Q", "reference_answer": "A", "evidence": "E",
                "entities": [], "question_type": "factual", "source": "s",
            }, ensure_ascii=False) + "\n", encoding="utf-8")
            vectors = {"T\nX": [1, 0], "Q\nfactual": [1, 0], request()["question"]: [1, 0],
                       request()["semantic_query"]: [0, 1]}
            encoder = RecordingEncoder(vectors, dimension=2)
            index, _ = build_vector_index(
                root / "index", encoder=encoder, corpus_source=corpus_source, qa_source=qa_source,
            )
            encoder.query_batches.clear()
            result = HybridRetriever(
                vector=KnowledgeVectorRetriever(index, encoder),
                config=HybridRetrievalConfig(enable_graph=False),
            ).retrieve(request())
            self.assertEqual(encoder.query_batches, [
                [request()["question"], request()["semantic_query"]],
            ])
            self.assertEqual({item["source_kind"] for item in result["evidence"]}, {"corpus", "qa"})


class HybridBehaviorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        graph_path = Path(self.temp.name) / "graph.tsv"
        write_graph(graph_path)
        self.graph = TomatoAdapter(graph_path)

    def tearDown(self):
        self.temp.cleanup()

    def test_unlinkable_canonical_falls_back_to_mention_not_direct_query(self):
        value = request(entities=[{
            "mention": "叶霉病", "entity_type": "DISEASE",
            "canonical_name": "不存在实体", "confidence": 0.99,
        }])
        result = HybridRetriever(graph=self.graph).retrieve(value)
        self.assertEqual(result["matched_entities"][0]["linked_from"], "mention")
        self.assertTrue(result["evidence"])
        self.assertNotIn("不存在实体", [item["entity"] for item in result["matched_entities"]])

    def test_entity_failure_still_runs_unified_vector_search(self):
        vector = StaticVectorRetriever([corpus_hit(), qa_hit()])
        value = request(
            question="未知病害怎么办？",
            entities=[{"mention": "未知病害", "entity_type": "DISEASE", "canonical_name": "不存在", "confidence": 0.5}],
        )
        result = HybridRetriever(graph=self.graph, vector=vector).retrieve(value)
        self.assertEqual(result["diagnostics"]["graph"]["status"], "no_entity_match")
        self.assertEqual({item["source_kind"] for item in result["evidence"]}, {"corpus", "qa"})
        self.assertEqual(len(vector.calls), 1)

    def test_missing_graph_route_is_reported_while_vectors_continue(self):
        result = HybridRetriever(graph=None, vector=StaticVectorRetriever([corpus_hit()])).retrieve(request())
        self.assertEqual(result["diagnostics"]["graph"]["status"], "unavailable")
        self.assertEqual(result["diagnostics"]["vector"]["status"], "searched")

    def test_rrf_ignores_raw_scores_applies_quota_and_keeps_cross_source(self):
        vector = StaticVectorRetriever([
            corpus_hit("same", "相同内容", score=0.01),
            qa_hit("same", "相同内容", score=0.99),
            corpus_hit("c2", "第二条", score=0.99),
        ])
        result = HybridRetriever(
            graph=self.graph, vector=vector,
            config=HybridRetrievalConfig(vector_quota=2),
        ).retrieve(request())
        self.assertEqual([item["source_kind"] for item in result["evidence"]], ["graph", "corpus", "qa"])
        vector_evidence = result["evidence"][1:]
        self.assertEqual([item["evidence_id"] for item in vector_evidence], ["corpus:same", "qa:same"])
        self.assertEqual(vector_evidence[0]["score"], 0.01)
        self.assertEqual([item["metadata"]["source_rank"] for item in vector_evidence], [1, 2])
        self.assertGreater(vector_evidence[0]["metadata"]["rrf_score"], vector_evidence[1]["metadata"]["rrf_score"])
        self.assertTrue(all(item["metadata"]["retrieval_route"] == "vector" for item in vector_evidence))
        self.assertTrue(result["diagnostics"]["vector"]["limited"])
        self.assertEqual(result["diagnostics"]["vector"]["source_counts"], {
            "corpus": {"candidate_count": 2, "adopted_count": 1},
            "qa": {"candidate_count": 1, "adopted_count": 1},
        })

    def test_same_source_ids_are_deduplicated(self):
        hit = corpus_hit("same", "文本")
        result = HybridRetriever(
            vector=StaticVectorRetriever([hit, hit]), config=HybridRetrievalConfig(enable_graph=False),
        ).retrieve(request())
        self.assertEqual(len(result["evidence"]), 1)

    def test_mock_only_status_and_complete_record_budgeting(self):
        text = "长" * 2000

        result = HybridRetriever(
            vector=StaticVectorRetriever([corpus_hit("long", text)]), config=HybridRetrievalConfig(
                enable_graph=False, max_context_chars=512,
            )
        ).retrieve(request())
        self.assertEqual(result["status"], "no_evidence")
        self.assertNotIn(text[:100], result["context"])
        self.assertTrue(result["diagnostics"]["total"]["limited"])

    def test_mock_flag_from_qa_is_propagated(self):
        result = HybridRetriever(
            vector=StaticVectorRetriever([qa_hit(is_mock=True)]), config=HybridRetrievalConfig(enable_graph=False),
        ).retrieve(request())
        self.assertEqual(result["status"], "mock_only")
        self.assertTrue(result["evidence"][0]["is_mock"])

    def test_single_route_exception_does_not_block_other_routes_or_leak_message(self):
        class BrokenVector:
            def search(self, question, *, semantic_query="", limit=8):
                raise RuntimeError("secret-token-value")

        result = HybridRetriever(graph=self.graph, vector=BrokenVector()).retrieve(request())
        self.assertEqual(result["diagnostics"]["vector"]["status"], "error")
        self.assertIn("graph", {item["source_kind"] for item in result["evidence"]})
        self.assertEqual(result["warnings"], ["vector_error:RuntimeError"])
        self.assertNotIn("secret-token-value", json.dumps(result))

    def test_graph_schema_and_search_failures_are_isolated_from_vector_route(self):
        for operation in ("get_schema", "retrieve"):
            with self.subTest(operation=operation), patch.object(
                self.graph, operation, side_effect=ValueError("secret-token-value"),
            ):
                result = HybridRetriever(
                    graph=self.graph, vector=StaticVectorRetriever([qa_hit()]),
                ).retrieve(request())
            self.assertEqual(result["diagnostics"]["graph"]["status"], "error")
            self.assertEqual([item["source_kind"] for item in result["evidence"]], ["qa"])
            self.assertEqual(result["warnings"], ["graph_error:ValueError"])
            self.assertNotIn("secret-token-value", json.dumps(result))

    def test_route_initialization_errors_are_reported_and_disabled_routes_stay_disabled(self):
        result = HybridRetriever(
            graph=self.graph, route_errors={"vector": "FileNotFoundError"},
        ).retrieve(request())
        self.assertEqual(result["diagnostics"]["vector"]["status"], "error")
        self.assertEqual(result["warnings"], ["vector_error:FileNotFoundError"])
        self.assertEqual([item["source_kind"] for item in result["evidence"]], ["graph"])

        result = HybridRetriever(
            vector=StaticVectorRetriever([corpus_hit()]), route_errors={"graph": "OSError"},
        ).retrieve(request())
        self.assertEqual(result["diagnostics"]["graph"]["status"], "error")
        self.assertEqual(result["warnings"], ["graph_error:OSError"])
        self.assertEqual([item["source_kind"] for item in result["evidence"]], ["corpus"])

        result = HybridRetriever(
            route_errors={"vector": "RuntimeError"}, config=HybridRetrievalConfig(enable_vector=False),
        ).retrieve(request())
        self.assertEqual(result["diagnostics"]["vector"]["status"], "disabled")
        self.assertEqual(result["warnings"], [])

    def test_vector_failure_discards_partially_converted_hits(self):
        vector = StaticVectorRetriever([corpus_hit(), SimpleNamespace(record=None)])
        result = HybridRetriever(graph=self.graph, vector=vector).retrieve(request())
        self.assertEqual(result["diagnostics"]["vector"]["status"], "error")
        self.assertEqual(result["diagnostics"]["vector"]["candidate_count"], 0)
        self.assertEqual([item["source_kind"] for item in result["evidence"]], ["graph"])

    def test_graph_failure_discards_partially_converted_facts(self):
        graph_result = self.graph.retrieve({"keywords": ["叶霉病"], "direction": "incoming"})
        graph_result["facts"].append({"evidence_id": "broken"})
        with patch.object(self.graph, "retrieve", return_value=graph_result):
            result = HybridRetriever(
                graph=self.graph, vector=StaticVectorRetriever([qa_hit()]),
            ).retrieve(request())
        self.assertEqual(result["diagnostics"]["graph"]["status"], "error")
        self.assertEqual(result["diagnostics"]["graph"]["candidate_count"], 0)
        self.assertEqual([item["source_kind"] for item in result["evidence"]], ["qa"])

    def test_output_is_json_serializable_and_sources_are_complete(self):
        result = HybridRetriever(graph=self.graph).retrieve(request())
        json.dumps(result, ensure_ascii=False)
        self.assertEqual(result["schema_version"], "4.0")
        self.assertEqual(result["query_plan"]["schema_version"], "3.0")
        self.assertEqual(set(result["diagnostics"]), {"graph", "vector", "total"})
        self.assertTrue(all(item["source"] and item["evidence_id"] for item in result["evidence"]))
        graph = result["evidence"][0]
        self.assertIn("source_lines", graph["metadata"])
        self.assertIn("path_edge_ids", graph["metadata"])


class QALoaderTests(unittest.TestCase):
    def test_missing_fields_duplicate_ids_and_domain_mismatch(self):
        valid = {
            "id": "same", "question": "Q", "reference_answer": "A", "evidence": "E",
            "entities": [], "question_type": "factual", "source": "fixture",
        }
        cases = [
            [{key: value for key, value in valid.items() if key != "evidence"}],
            [valid, valid],
            [{**valid, "domain": "水稻栽培"}],
        ]
        for records in cases:
            with self.subTest(records=records), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "qa.jsonl"
                path.write_text(
                    "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in records),
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(ValueError, r"qa.jsonl:\d+"):
                    load_qa_jsonl(path)

    def test_skip_reports_safe_location_without_content(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "qa.jsonl"
            path.write_text(
                '{"secret":"do-not-leak"}\n' + json.dumps({
                    "id": "ok", "question": "Q", "reference_answer": "A", "evidence": "E",
                    "entities": [], "question_type": "factual", "source": "fixture",
                }) + "\n", encoding="utf-8",
            )
            pairs, issues = load_qa_jsonl(path, on_error="skip")
            self.assertEqual([pair.id for pair in pairs], ["ok"])
            self.assertEqual(issues[0].line, 1)
            self.assertNotIn("do-not-leak", repr(issues))


if __name__ == "__main__":
    unittest.main()
