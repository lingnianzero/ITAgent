import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import numpy as np

from corpus_adapter import CorpusChunk, build_corpus_index
from embedding_encoder import BgeM3Config, BgeM3EmbeddingEncoder, FakeEmbeddingEncoder
from knowledge_adapter import (
    KnowledgeRecord,
    KnowledgeVectorRetriever,
    QASourceAdapter,
    build_vector_index,
)
from qa_adapter import QAPair


class RecordingEncoder(FakeEmbeddingEncoder):
    def __init__(self):
        super().__init__({
            "Title\nCorpus text": [0.8, 0.6],
            "Question\nEntity\nmanagement": [1.0, 0.0],
            "Other\nUnrelated": [0.0, 1.0],
            "query": [1.0, 0.0], "enhanced": [0.0, 1.0],
        }, dimension=2)
        self.query_batches = []
        self.document_batches = []
        self.encoding_config = {"max_length": 512, "query_prefix": "", "document_prefix": ""}

    def encode_queries(self, texts):
        self.query_batches.append(list(texts))
        return super().encode_queries(texts)

    def encode_documents(self, texts):
        self.document_batches.append(list(texts))
        return super().encode_documents(texts)


class KnowledgeIndexTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.corpus = self.root / "corpus.jsonl"
        self.qa = self.root / "qa.jsonl"
        self.directory = self.root / "index"
        self.corpus.write_text(json.dumps({
            "chunk_id": "same", "title": "Title", "text": "Corpus text", "source": "fixture://corpus",
            "domain": "番茄栽培", "is_mock": True,
        }, ensure_ascii=False) + "\n", encoding="utf-8")
        self.qa.write_text(json.dumps({
            "id": "same", "question": "Question", "reference_answer": "Answer", "evidence": "Original evidence",
            "entities": ["Entity"], "question_type": "management", "source": "fixture://qa",
            "original_record_id": "parent-1", "source_name": "Original publication", "language": "en",
            "answer_keywords": ["Keyword"], "is_mock": True, "is_verified": False,
        }) + "\n", encoding="utf-8")
        self.encoder = RecordingEncoder()

    def build(self, **kwargs):
        return build_vector_index(
            self.directory, encoder=self.encoder, corpus_source=self.corpus, qa_source=self.qa, **kwargs,
        )

    def load(self):
        return KnowledgeVectorRetriever.load(
            self.directory, encoder=self.encoder, corpus_source=self.corpus, qa_source=self.qa,
        )

    def test_shared_top_k_namespaced_ids_and_payload_round_trip(self):
        index, issues = self.build()
        self.assertEqual(issues, [])
        self.assertEqual(index.manifest["data_type"], "knowledge")
        self.assertEqual(index.manifest["format_version"], "3")
        self.assertEqual(index.manifest["record_count"], 2)
        self.assertEqual(self.encoder.document_batches, [["Title\nCorpus text", "Question\nEntity\nmanagement"]])
        np.testing.assert_allclose(np.linalg.norm(index.vectors, axis=1), 1.0)
        hits = self.load().search("query", limit=2)
        self.assertEqual([hit.record.id for hit in hits], ["qa:same", "corpus:same"])
        self.assertGreater(hits[0].score, hits[1].score)
        self.assertEqual([hit.record.id for hit in self.load().search("query", limit=1)], ["qa:same"])
        qa = hits[0].record
        self.assertEqual(json.loads(qa.content), {
            "question": "Question", "reference_answer": "Answer", "evidence": "Original evidence",
        })
        self.assertEqual(qa.evidence_metadata["original_record_id"], "parent-1")
        self.assertEqual(qa.evidence_metadata["answer_keywords"], ["Keyword"])
        self.assertEqual(qa.evidence_metadata["language"], "en")
        self.assertFalse(qa.is_verified)
        self.assertTrue(qa.is_mock)
        self.assertTrue(hits[1].record.is_mock)
        self.assertEqual(hits[1].record.content, "Corpus text")
        self.assertNotIn("Answer", qa.retrieval_text)

    def test_original_and_enhancement_are_encoded_once_and_best_score_wins(self):
        index, _ = self.build()
        retriever = KnowledgeVectorRetriever(index, self.encoder)
        hits = retriever.search("query", semantic_query="enhanced")
        self.assertEqual(self.encoder.query_batches, [["query", "enhanced"]])
        self.assertAlmostEqual(hits[0].score, 1.0)
        self.encoder.query_batches.clear()
        retriever.search("query", semantic_query=" query ")
        self.assertEqual(self.encoder.query_batches, [["query"]])

    def test_global_ranking_has_no_per_type_quota_and_ties_are_stable(self):
        records = [json.loads(self.qa.read_text(encoding="utf-8"))]
        records.extend({**records[0], "id": str(i)} for i in range(4))
        self.qa.write_text("\n".join(json.dumps(record) for record in records), encoding="utf-8")
        self.build()
        hits = self.load().search("query", limit=4)
        self.assertEqual([hit.record.id for hit in hits], ["qa:0", "qa:1", "qa:2", "qa:3"])
        self.assertTrue(all(hit.record.source_kind == "qa" for hit in hits))

    def test_either_source_can_be_indexed_alone(self):
        for kind, source in (("corpus", self.corpus), ("qa", self.qa)):
            with self.subTest(kind=kind):
                args = {kind + "_source": source}
                index, _ = build_vector_index(self.directory, encoder=self.encoder, **args)
                self.assertEqual(index.manifest["record_count"], 1)
                loaded = KnowledgeVectorRetriever.load(self.directory, encoder=self.encoder, **args)
                self.assertEqual(loaded.search("query")[0].record.source_kind, kind)

    def test_any_source_change_or_omission_invalidates_index(self):
        for source in (self.corpus, self.qa):
            with self.subTest(source=source.name):
                self.build()
                source.write_text(source.read_text(encoding="utf-8") + "\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "sources"):
                    self.load()
        self.build()
        with self.assertRaisesRegex(ValueError, "sources"):
            KnowledgeVectorRetriever.load(self.directory, encoder=self.encoder, corpus_source=self.corpus)

    def test_encoding_and_document_template_changes_invalidate_index(self):
        self.build()
        for key, value in (("max_length", 256), ("query_prefix", "query: "), ("document_prefix", "text: ")):
            with self.subTest(key=key), patch.dict(self.encoder.encoding_config, {key: value}):
                with self.assertRaisesRegex(ValueError, "encoding_config"):
                    self.load()
        with patch.object(QASourceAdapter, "template_version", "question-answer-v2"):
            with self.assertRaisesRegex(ValueError, "document_templates"):
                self.load()
        with patch("knowledge_adapter.RECORD_SCHEMA_VERSION", "3"):
            with self.assertRaisesRegex(ValueError, "record_schema_version"):
                self.load()

    def test_bge_fingerprint_tracks_actual_config_without_loading_model(self):
        encoder = BgeM3EmbeddingEncoder.__new__(BgeM3EmbeddingEncoder)
        encoder.config = BgeM3Config()
        expected = {"max_length": 512, "query_prefix": "", "document_prefix": ""}
        self.assertEqual(encoder.encoding_config, expected)
        encoder.config = replace(encoder.config, max_length=256, query_prefix="query: ")
        self.assertEqual(encoder.encoding_config, {**expected, "max_length": 256, "query_prefix": "query: "})

    def test_missing_sources_and_legacy_index_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "at least one"):
            build_vector_index(self.directory, encoder=self.encoder)
        with self.assertRaisesRegex(ValueError, "different files"):
            build_vector_index(self.directory, encoder=self.encoder, corpus_source=self.corpus, qa_source=self.corpus)
        legacy = build_corpus_index(self.corpus, self.directory, encoder=self.encoder)
        with self.assertRaisesRegex(ValueError, "unified knowledge index"):
            KnowledgeVectorRetriever(legacy, self.encoder)
        with self.assertRaisesRegex(ValueError, "incompatible"):
            self.load()

    def test_mock_qa_flag_validation_and_safe_skipped_record_reporting(self):
        good = self.qa.read_text(encoding="utf-8")
        self.qa.write_text('{"secret":"do-not-expose"}\n' + good, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "invalid QA record"):
            self.build()
        _, issues = self.build(on_error="skip")
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].line, 1)
        self.assertNotIn("do-not-expose", repr(issues))
        record = json.loads(good)
        self.assertTrue(QAPair.from_record(record).is_mock)
        with self.assertRaisesRegex(ValueError, "is_mock"):
            QAPair.from_record({**record, "is_mock": "true"})

    def test_corrupt_or_duplicate_unified_records_are_rejected(self):
        self.build()
        records_path = self.directory / "records.jsonl"
        values = [json.loads(line) for line in records_path.read_text(encoding="utf-8").splitlines()]
        values[1] = values[0]
        records_path.write_text("\n".join(json.dumps(value) for value in values), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "duplicate knowledge"):
            self.load()
        valid = KnowledgeRecord.from_corpus(CorpusChunk("c1", "Text", "source"))
        with self.assertRaisesRegex(ValueError, "native ID"):
            replace(valid, id="qa:c1")


if __name__ == "__main__":
    unittest.main()
