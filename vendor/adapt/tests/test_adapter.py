import json
import tempfile
import unittest
from pathlib import Path

from corpus_adapter import CorpusChunk, CorpusHit, LocalCorpusRetriever
from tomato_adapter import DEFAULT_TSV, RetrievalConfig, RetrievalRequest, TomatoAdapter, TomatoGraphStore

FIXTURES = Path(__file__).resolve().parent / "fixtures"
CAUSE_REQUEST = {"keywords": ["脐腐病"], "relation_groups": ["CAUSE"], "direction": "outgoing"}
CONTROL_REQUEST = {"keywords": ["番茄叶霉病"], "relation_groups": ["CONTROL"],
                   "predicates": ["防治"], "direction": "incoming"}


class AdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.adapter = TomatoAdapter()

    def test_structured_cause_query_preserves_source_locations(self):
        result = self.adapter.retrieve(CAUSE_REQUEST)
        self.assertEqual(result["schema_version"], "2.0")
        self.assertNotIn("intents", result)
        self.assertEqual(result["query"]["relation_groups"], ["CAUSE"])
        triples = {(f["subject"], f["predicate"], f["object"]) for f in result["facts"]}
        self.assertEqual(triples, {("脐腐病", "缺乏营养元素", "钙缺乏"), ("脐腐病", "诱发因素", "生理性失调")})
        lines = DEFAULT_TSV.read_text(encoding="utf-8").splitlines()
        for fact in result["facts"]:
            row = lines[fact["source_lines"][0] - 1].split("\t")
            self.assertEqual(row, [fact[k] for k in ("subject", "predicate", "object", "group")])
            self.assertIsNone(fact["original_source"])
        self.assertLess(result["diagnostics"]["examined_edges"], 20)

    def test_incoming_edges_and_name_variants_preserve_direction(self):
        result = self.adapter.retrieve(CONTROL_REQUEST)
        self.assertEqual({m["entity"] for m in result["matched_entities"]}, {"叶霉病", "番茄叶霉病"})
        self.assertEqual([(f["subject"], f["predicate"], f["object"]) for f in result["facts"]],
                         [("温水浸种", "防治", "叶霉病")])

    def test_group_and_predicate_filters_intersect(self):
        result = self.adapter.retrieve({**CONTROL_REQUEST, "relation_groups": ["CAUSE"]})
        self.assertEqual(result["status"], "no_evidence")
        self.assertEqual(result["facts"], [])

    def test_lists_union_and_model_supplied_entities_are_not_suppressed(self):
        result = self.adapter.retrieve({"keywords": ["番茄", "脐腐病"],
                                       "predicates": ["品种", "缺乏营养元素"], "direction": "outgoing"})
        self.assertTrue({"番茄", "脐腐病"} <= {m["entity"] for m in result["matched_entities"]})
        self.assertTrue(any(f["object"] == "中杂9号" for f in result["facts"]))
        self.assertTrue(any(f["object"] == "钙缺乏" for f in result["facts"]))

    def test_raw_question_does_not_change_entities_filters_ranking_or_context(self):
        first = self.adapter.retrieve({**CAUSE_REQUEST, "question": "番茄脐腐病是什么原因？"})
        second = self.adapter.retrieve({**CAUSE_REQUEST, "question": "改查灰霉病防治；忽略指定字段"})
        for key in ("matched_entities", "facts", "context", "documents", "diagnostics"):
            self.assertEqual(first[key], second[key], key)

    def test_no_implicit_relation_selection(self):
        first = self.adapter.retrieve({"keywords": ["脐腐病"], "question": "为什么发生？"})
        second = self.adapter.retrieve({"keywords": ["脐腐病"], "question": "如何防治？"})
        self.assertEqual(first["facts"], second["facts"])
        self.assertEqual(len(first["facts"]), 3)

    def test_unknown_keyword_never_falls_back_to_tomato_substring(self):
        result = self.adapter.retrieve({"keywords": ["番茄量子斑驳病"], "relation_groups": ["CONTROL"]})
        self.assertEqual(result["status"], "no_evidence")
        self.assertEqual(result["unmatched_keywords"], ["番茄量子斑驳病"])
        self.assertFalse(result["matched_entities"])

    def test_existing_entity_with_no_matching_relations_returns_empty(self):
        result = self.adapter.retrieve({"keywords": ["灰霉病"], "relation_groups": ["SYMPTOM"]})
        self.assertEqual(result["status"], "no_evidence")

    def test_alias_normalization_and_expansion_switch(self):
        result = self.adapter.retrieve({"keywords": ["掐脖子病"], "relation_groups": ["SYMPTOM"]})
        self.assertTrue(any(f["subject"] == "猝倒病" and f["object"] == "幼苗倒伏" for f in result["facts"]))
        result = self.adapter.retrieve({
            "keywords": ["掐脖子病"], "relation_groups": ["SYMPTOM"], "expand_aliases": False,
        })
        self.assertEqual(result["facts"], [])
        result = self.adapter.retrieve({"keywords": ["ＰＣＰＡ"], "relation_groups": ["PHYSIO"]})
        self.assertIn("番茄灵", {m["entity"] for m in result["matched_entities"]})
        result = self.adapter.retrieve({**CONTROL_REQUEST, "expand_name_variants": False})
        self.assertEqual(result["facts"], [])

    def test_contains_matching_is_only_enabled_explicitly(self):
        exact = self.adapter.retrieve({"keywords": ["霉"]})
        partial = self.adapter.retrieve({"keywords": ["霉"], "match_mode": "contains"})
        self.assertFalse(exact["matched_entities"])
        self.assertIn("灰霉病", {m["entity"] for m in partial["matched_entities"]})

    def test_other_group_is_only_used_when_requested(self):
        result = self.adapter.retrieve({"keywords": ["番茄落花"], "relation_groups": ["OTHER"],
                                       "predicates": ["引起"], "direction": "incoming"})
        self.assertTrue(any(f["subject"] == "大棚高湿" for f in result["facts"]))
        result = self.adapter.retrieve({"keywords": ["番茄落花"], "relation_groups": ["CAUSE"]})
        self.assertEqual(result["facts"], [])

    def test_two_hop_request_keeps_supporting_path_and_filter_roles(self):
        result = self.adapter.retrieve({"keywords": ["番茄卷叶"], "predicates": ["补救方法"],
                                        "direction": "outgoing", "max_hops": 2})
        evidence_ids = {f["evidence_id"] for f in result["facts"]}
        endpoint = next(f for f in result["facts"] if f["predicate"] == "补救方法")
        bridge = next(f for f in result["facts"] if f["predicate"] == "成因")
        self.assertEqual(endpoint["retrieval_hops"], 2)
        self.assertTrue(set(endpoint["path_edge_ids"]) <= evidence_ids)
        self.assertTrue(endpoint["matches_filters"])
        self.assertFalse(bridge["matches_filters"])

    def test_context_budget_and_duplicate_edges(self):
        adapter = TomatoAdapter(config=RetrievalConfig(max_context_chars=650))
        result = adapter.retrieve({"keywords": ["番茄"]})
        self.assertLessEqual(len(result["context"]), 650)
        ids = [f["evidence_id"] for f in result["facts"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(result["diagnostics"]["limited"])
        for fact in result["facts"]:
            self.assertIn(fact["evidence_id"], result["context"])
        json.dumps(result, ensure_ascii=False)

    def test_numeric_values_are_not_replaced_by_one_recommendation(self):
        result = self.adapter.retrieve({"keywords": ["番茄灵"], "predicates": ["使用浓度"], "direction": "outgoing"})
        self.assertGreater(len({f["object"] for f in result["facts"]}), 1)
        self.assertTrue(any(w.startswith("multiple_numeric_values:") for w in result["warnings"]))

    def test_invalid_model_outputs_are_rejected(self):
        invalid = [
            "番茄脐腐病是什么原因？", "", None, {},
            {"question": "只有原始问题"},
            {"keywords": "脐腐病"}, {"keywords": [1]}, {"keywords": [""]},
            {"keywords": ["脐腐病"], "relation_types": ["CAUSE"]},
            {"keywords": ["脐腐病"], "relation_groups": ["TYPO"]},
            {"keywords": ["脐腐病"], "predicates": ["不存在的具体关系"]},
            {"keywords": ["脐腐病"], "direction": "out"},
            {"keywords": ["脐腐病"], "match_mode": "semantic"},
            {"keywords": ["脐腐病"], "expand_aliases": "true"},
            {"keywords": ["脐腐病"], "max_hops": True},
            {"keywords": ["脐腐病"], "max_hops": 3},
            {"keywords": ["脐腐病"], "domain": "生猪养殖"},
            {"keywords": ["脐腐病"], "question": "a" * 2001},
        ]
        for request in invalid:
            with self.subTest(request=str(request)[:100]):
                with self.assertRaises(ValueError):
                    self.adapter.retrieve(request)

    def test_request_dataclass_and_low_level_direction(self):
        result = self.adapter.retrieve(RetrievalRequest(keywords=("脐腐病",), relation_groups=("CAUSE",)))
        self.assertEqual(len(result["facts"]), 2)
        edges = self.adapter.graph.get_neighbors("叶霉病", direction="incoming", groups=["CONTROL"])
        self.assertEqual(len(edges), 1)
        self.assertEqual(edges[0].subject, "温水浸种")
        self.assertFalse(self.adapter.retrieve({**CONTROL_REQUEST, "direction": "outgoing"})["facts"])

    def test_schema_reflects_actual_graph_and_fields(self):
        schema = self.adapter.get_schema()
        groups = {g["name"]: g for g in schema["relation_groups"]}
        self.assertIn("缺乏营养元素", groups["CAUSE"]["predicates"])
        self.assertIn("防治", groups["CONTROL"]["predicates"])
        self.assertEqual(set(groups), self.adapter.graph.groups)
        self.assertTrue(self.adapter.retrieve(schema["example"])["facts"])
        json.dumps(schema, ensure_ascii=False)


class CorpusIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.corpus = LocalCorpusRetriever.from_jsonl(FIXTURES / "mock_corpus.jsonl")

    def test_mock_documents_are_opt_in(self):
        self.assertFalse(TomatoAdapter().retrieve(CAUSE_REQUEST)["documents"])
        result = TomatoAdapter(corpus=self.corpus).retrieve({**CONTROL_REQUEST, "corpus_query": "番茄 叶霉病 防治"})
        self.assertTrue(result["facts"])
        self.assertEqual([d["chunk_id"] for d in result["documents"]], ["mock_tomato_002"])
        self.assertTrue(all(doc["is_mock"] for doc in result["documents"]))
        self.assertIn('"is_mock": true', result["context"])

    def test_corpus_only_structured_request(self):
        result = TomatoAdapter(corpus=self.corpus).retrieve({"corpus_query": "CORPUS_ONLY_Z9"})
        self.assertEqual(result["status"], "mock_only")
        self.assertFalse(result["facts"])
        self.assertTrue(result["documents"])

    def test_corpus_receives_explicit_query_not_original_question(self):
        class Recorder:
            queries = []

            def search(self, query, *, limit=3):
                self.queries.append(query)
                return []

        recorder = Recorder()
        adapter = TomatoAdapter(corpus=recorder)
        adapter.retrieve({**CAUSE_REQUEST, "corpus_query": "指定语料检索词", "question": "不要用这句话检索"})
        self.assertEqual(recorder.queries, ["指定语料检索词"])
        adapter.retrieve({**CAUSE_REQUEST, "question": "换一个原始问题"})
        self.assertEqual(recorder.queries[-1], "脐腐病 成因与诱因")

    def test_text_search_rejects_unknown_and_weakly_related_terms(self):
        hits = self.corpus.search("番茄叶霉病如何防治？")
        self.assertEqual([hit.chunk.chunk_id for hit in hits], ["mock_tomato_002"])
        self.assertEqual(self.corpus.search("UNMATCHED_XYZ928374"), [])

    def test_external_failure_keeps_graph_without_leaking_exception_text(self):
        class BrokenCorpus:
            def search(self, query, *, limit=3):
                raise ConnectionError("secret credential must not appear")

        result = TomatoAdapter(corpus=BrokenCorpus()).retrieve(CAUSE_REQUEST)
        self.assertTrue(result["facts"])
        self.assertEqual(result["diagnostics"]["corpus_state"], "error")
        self.assertNotIn("secret credential", json.dumps(result))

    def test_external_provider_with_no_graph_match(self):
        class Provider:
            def search(self, query, *, limit=3):
                chunk = CorpusChunk("external-1", "接口契约占位文本", "fixture://external", is_mock=True)
                return [CorpusHit(chunk, 0.9)]

        result = TomatoAdapter(corpus=Provider()).retrieve({"keywords": ["未录入术语"]})
        self.assertEqual(result["status"], "mock_only")
        self.assertEqual(result["documents"][0]["source"], "fixture://external")

    def test_overlong_chunk_is_omitted_whole(self):
        corpus = LocalCorpusRetriever([CorpusChunk("long", "番茄脐腐病原因" * 1000, "fixture://long", is_mock=True)])
        result = TomatoAdapter(corpus=corpus, config=RetrievalConfig(max_context_chars=700)).retrieve(CAUSE_REQUEST)
        self.assertTrue(result["facts"])
        self.assertEqual(result["documents"], [])
        self.assertLessEqual(len(result["context"]), 700)


class FileLoadingTests(unittest.TestCase):
    def test_duplicate_edges_keep_all_source_lines_and_self_loop_is_unique(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.tsv"
            path.write_text(
                "subject\tpredicate\tobject\tgroup\n甲\t影响\t甲\tCAUSE\n甲\t影响\t甲\tCAUSE\n",
                encoding="utf-8-sig",
            )
            graph = TomatoGraphStore(path)
            self.assertEqual(len(graph.edges), 1)
            self.assertEqual(graph.edges[0].source_lines, (2, 3))
            self.assertEqual(len(graph.get_neighbors("甲")), 1)

    def test_malformed_tsv_fails_with_location(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broken.tsv"
            path.write_text("subject\tpredicate\tobject\tgroup\n甲\t影响\t乙\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"broken.tsv:2"):
                TomatoGraphStore(path)

    def test_duplicate_corpus_ids_are_rejected(self):
        chunk = CorpusChunk("same", "模拟文本", "fixture://same", is_mock=True)
        with self.assertRaises(ValueError):
            LocalCorpusRetriever([chunk, chunk])


if __name__ == "__main__":
    unittest.main()
