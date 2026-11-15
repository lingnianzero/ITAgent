import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from domain_config import DomainSpec
from embedding_encoder import FakeEmbeddingEncoder
from generic_graph import GenericGraphAdapter
from knowledge_adapter import (
    DEFAULT_SOURCE_ADAPTERS,
    KnowledgeRecord,
    KnowledgeVectorRetriever,
    build_knowledge_index,
)
from pipeline import RAGPipeline, RetrievalPipeline
from pipeline_cli import main as pipeline_cli


def marine_spec() -> DomainSpec:
    return DomainSpec.from_mapping({
        "domain": {
            "id": "marine_health",
            "display_name": "Marine Animal Health",
            "entity_types": ["MARINE_DISEASE", "SPECIES", "TREATMENT"],
        },
        "graph": {
            "alias_predicates": ["also_known_as"],
            "bridge_predicates": ["affects"],
            "group_labels": {"CONTROL": "Control", "SYMPTOM": "Symptoms"},
        },
        "retrieval": {"max_context_chars": 4000},
        "answer_policy": {"rules": ["evidence_only", "disclose_insufficient_evidence"]},
    })


class StaticPlanner:
    def __init__(self, plan):
        self.plan_value = plan
        self.schema = None

    def plan(self, question, *, domain_schema):
        self.schema = domain_schema
        return {**self.plan_value, "question": question}


class RecordingAnswerGenerator:
    def __init__(self, answer="Use the attributed evidence."):
        self.result = answer
        self.package = None

    def answer(self, question, *, evidence_package):
        self.package = evidence_package
        return self.result


class ManualSourceAdapter:
    source_kind = "manual"
    template_version = "manual-title-body-v1"

    def load(self, path, *, domain, on_error="raise"):
        records = []
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            value = json.loads(line)
            records.append(KnowledgeRecord(
                id="manual:" + value["id"],
                source_kind="manual",
                retrieval_text=value["title"] + "\n" + value["body"],
                content=value["body"],
                source=value["source"],
                domain=domain,
                metadata={"title": value["title"]},
                payload=value,
            ))
        return records, []


class GenericPipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.spec = marine_spec()
        self.config_path = self.root / "domain.toml"
        self.config_path.write_text(
            "[domain]\n"
            'id = "marine_health"\n'
            'display_name = "Marine Animal Health"\n'
            'entity_types = ["MARINE_DISEASE", "SPECIES", "TREATMENT"]\n\n'
            "[graph]\n"
            'alias_predicates = ["also_known_as"]\n'
            'bridge_predicates = ["affects"]\n\n'
            "[graph.group_labels]\n"
            'CONTROL = "Control"\n'
            'SYMPTOM = "Symptoms"\n\n'
            "[retrieval]\n"
            "max_context_chars = 4000\n\n"
            "[answer_policy]\n"
            'rules = ["evidence_only", "disclose_insufficient_evidence"]\n',
            encoding="utf-8",
        )
        self.graph_path = self.root / "graph.tsv"
        self.graph_path.write_text(
            "subject\tpredicate\tobject\tgroup\n"
            "white spot\taffects\tshrimp\tSYMPTOM\n"
            "water exchange\tcontrols\twhite spot\tCONTROL\n",
            encoding="utf-8",
        )
        self.corpus = self.root / "corpus.jsonl"
        self.corpus.write_text(json.dumps({
            "chunk_id": "c1", "title": "White spot", "text": "Monitor pond conditions.",
            "source": "fixture://marine-corpus", "domain": self.spec.domain_id,
        }) + "\n", encoding="utf-8")
        self.qa = self.root / "qa.jsonl"
        self.qa.write_text(json.dumps({
            "id": "q1", "question": "How is white spot managed?", "reference_answer": "Check water.",
            "evidence": "Pond monitoring is recorded.", "entities": ["white spot"],
            "question_type": "management", "source": "fixture://marine-qa", "domain": self.spec.domain_id,
        }) + "\n", encoding="utf-8")
        self.encoder = FakeEmbeddingEncoder()
        self.index_path = self.root / "index"
        sources = {"corpus": self.corpus, "qa": self.qa}
        adapters = {kind: DEFAULT_SOURCE_ADAPTERS[kind] for kind in sources}
        build_knowledge_index(
            self.index_path,
            encoder=self.encoder,
            sources=sources,
            adapters=adapters,
            domain=self.spec.domain_id,
        )
        vector = KnowledgeVectorRetriever.load_sources(
            self.index_path,
            encoder=self.encoder,
            sources=sources,
            adapters=adapters,
            domain=self.spec.domain_id,
        )
        self.pipeline = RetrievalPipeline(
            self.spec,
            graph=GenericGraphAdapter(self.graph_path, self.spec),
            vector=vector,
        )
        self.question = "How should white spot in shrimp be managed?"
        self.plan = {
            "schema_version": "3.0",
            "question": self.question,
            "entities": [{
                "mention": "white spot", "canonical_name": "white spot",
                "entity_type": "MARINE_DISEASE", "confidence": 0.97,
            }],
            "intent": "CONTROL",
            "graph_query": {
                "relation_groups": ["CONTROL"], "predicates": [],
                "direction": "incoming", "max_hops": 1,
            },
            "semantic_query": "white spot shrimp control",
        }

    def test_non_tomato_domain_runs_without_core_changes(self):
        result = self.pipeline.retrieve(self.plan)
        self.assertEqual(result["domain"], "marine_health")
        self.assertEqual(result["schema_version"], "4.0")
        self.assertEqual(
            {item["source_kind"] for item in result["evidence"]},
            {"graph", "corpus", "qa"},
        )
        self.assertEqual(result["matched_entities"][0]["entity_type"], "MARINE_DISEASE")
        self.assertIn("Marine Animal Health", result["context"])

    def test_end_to_end_pipeline_uses_injected_planner_and_answer_generator(self):
        planner = StaticPlanner(self.plan)
        generator = RecordingAnswerGenerator()
        result = RAGPipeline(self.pipeline, planner=planner, answer_generator=generator).run(self.question)
        self.assertEqual(result["schema_version"], "1.0")
        self.assertEqual(result["domain"], "marine_health")
        self.assertEqual(result["answer"], "Use the attributed evidence.")
        self.assertEqual(planner.schema["domain"]["id"], "marine_health")
        self.assertEqual(generator.package["schema_version"], "4.0")

    def test_domain_contract_and_model_boundaries_are_enforced(self):
        invalid = {**self.plan, "entities": [{**self.plan["entities"][0], "entity_type": "DISEASE"}]}
        with self.assertRaisesRegex(ValueError, "unknown entity types"):
            self.pipeline.retrieve(invalid)

        class RewritingPlanner:
            def plan(inner_self, question, *, domain_schema):
                return {**self.plan, "question": "rewritten question"}

        with self.assertRaisesRegex(ValueError, "preserve the original question"):
            RAGPipeline(
                self.pipeline,
                planner=RewritingPlanner(),
                answer_generator=RecordingAnswerGenerator(),
            ).run(self.question)
        with self.assertRaisesRegex(ValueError, "non-empty string"):
            RAGPipeline(
                self.pipeline,
                planner=StaticPlanner(self.plan),
                answer_generator=RecordingAnswerGenerator(""),
            ).run(self.question)

    def test_custom_source_adapter_joins_the_same_vector_route(self):
        source = self.root / "manual.jsonl"
        source.write_text(json.dumps({
            "id": "m1", "title": "Field manual", "body": "Isolate affected ponds.",
            "source": "fixture://manual",
        }) + "\n", encoding="utf-8")
        index_path = self.root / "manual-index"
        adapter = ManualSourceAdapter()
        build_knowledge_index(
            index_path,
            encoder=self.encoder,
            sources={"manual": source},
            adapters={"manual": adapter},
            domain=self.spec.domain_id,
        )
        vector = KnowledgeVectorRetriever.load_sources(
            index_path,
            encoder=self.encoder,
            sources={"manual": source},
            adapters={"manual": adapter},
            domain=self.spec.domain_id,
        )
        pipeline = RetrievalPipeline(self.spec, vector=vector)
        result = pipeline.retrieve(self.plan)
        self.assertEqual([item["source_kind"] for item in result["evidence"]], ["manual"])
        self.assertEqual(result["diagnostics"]["vector"]["source_counts"]["manual"], {
            "candidate_count": 1, "adopted_count": 1,
        })

    def test_source_adapter_cannot_cross_domain_boundary(self):
        class WrongDomainAdapter(ManualSourceAdapter):
            def load(inner_self, path, *, domain, on_error="raise"):
                records, issues = super().load(path, domain="another-domain", on_error=on_error)
                return records, issues

        source = self.root / "manual.jsonl"
        source.write_text(json.dumps({
            "id": "m1", "title": "Manual", "body": "Body", "source": "fixture://manual",
        }) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "domain does not match"):
            build_knowledge_index(
                self.root / "bad-index",
                encoder=self.encoder,
                sources={"manual": source},
                adapters={"manual": WrongDomainAdapter()},
                domain=self.spec.domain_id,
            )

    def test_generic_cli_schema_build_and_retrieve(self):
        output = io.StringIO()
        with redirect_stdout(output):
            pipeline_cli(["schema", "--config", str(self.config_path), "--graph", str(self.graph_path)])
        schema = json.loads(output.getvalue())
        self.assertEqual(schema["domain"]["id"], "marine_health")
        self.assertEqual(schema["graph"]["domain"], "marine_health")

        cli_index = self.root / "cli-index"
        sources = ["--source", f"corpus={self.corpus}", "--source", f"qa={self.qa}"]
        output = io.StringIO()
        with patch("pipeline_cli.BgeM3EmbeddingEncoder", side_effect=FakeEmbeddingEncoder), redirect_stdout(output):
            pipeline_cli([
                "build-index", "--config", str(self.config_path), *sources,
                "--index", str(cli_index),
            ])
        self.assertEqual(json.loads(output.getvalue())["manifest"]["record_count"], 2)

        request_path = self.root / "request.json"
        request_path.write_text(json.dumps(self.plan), encoding="utf-8")
        output = io.StringIO()
        with patch("pipeline_cli.BgeM3EmbeddingEncoder", side_effect=FakeEmbeddingEncoder), redirect_stdout(output):
            pipeline_cli([
                "retrieve", "--config", str(self.config_path), "--request", str(request_path),
                "--graph", str(self.graph_path), "--vector-index", str(cli_index), *sources,
            ])
        result = json.loads(output.getvalue())
        self.assertEqual(result["domain"], "marine_health")
        self.assertEqual({item["source_kind"] for item in result["evidence"]}, {"graph", "corpus", "qa"})


class DomainConfigTests(unittest.TestCase):
    def test_unknown_configuration_fields_are_rejected(self):
        value = marine_spec().to_dict()
        value["retrieval"]["typo"] = 1
        with self.assertRaisesRegex(ValueError, "unknown retrieval fields"):
            DomainSpec.from_mapping(value)


if __name__ == "__main__":
    unittest.main()
