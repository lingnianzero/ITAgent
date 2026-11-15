"""Public orchestration APIs for retrieval-only and end-to-end RAG pipelines."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from domain_config import DomainSpec
from hybrid_retriever import HybridRetrievalConfig, HybridRetriever
from pipeline_contracts import AnswerGenerator, GraphRetriever, QueryPlanner, VectorRetriever
from semantic_request import SemanticRetrievalRequest

PIPELINE_SCHEMA_VERSION = "1.0"


class RetrievalPipeline:
    """Execute a validated plan against graph and vector routes.

    This class is the deterministic core used by benchmarks and services.  It
    intentionally does not depend on an LLM SDK.
    """

    def __init__(
        self,
        spec: DomainSpec,
        *,
        graph: GraphRetriever | None = None,
        vector: VectorRetriever | None = None,
        config: HybridRetrievalConfig | None = None,
        route_errors: Mapping[str, str] | None = None,
    ) -> None:
        self.spec = spec
        self.graph = graph
        self.vector = vector
        self.retriever = HybridRetriever(
            graph=graph,
            vector=vector,
            config=config,
            domain_spec=spec,
            route_errors=route_errors,
        )

    def get_schema(self) -> dict:
        graph_schema = self.graph.get_schema() if self.graph is not None else None
        return {
            "schema_version": PIPELINE_SCHEMA_VERSION,
            "domain": self.spec.to_dict()["domain"],
            "entity_types": sorted(self.spec.entity_types),
            "graph": graph_schema,
            "retrieval": self.spec.to_dict()["retrieval"],
            "answer_policy": list(self.spec.answer_policy),
        }

    def retrieve(self, plan: SemanticRetrievalRequest | Mapping) -> dict:
        return self.retriever.retrieve(plan)


@dataclass(frozen=True)
class PipelineResult:
    schema_version: str
    domain: str
    question: str
    query_plan: dict
    retrieval: dict
    answer: str

    def to_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "domain": self.domain,
            "question": self.question,
            "query_plan": self.query_plan,
            "retrieval": self.retrieval,
            "answer": self.answer,
        }


class RAGPipeline:
    """Compose planning, deterministic retrieval, and answer generation.

    The planner and answer generator are injected protocols.  A deployment can
    use any hosted or local model, while tests can use deterministic fakes.
    """

    def __init__(
        self,
        retrieval: RetrievalPipeline,
        *,
        planner: QueryPlanner,
        answer_generator: AnswerGenerator,
    ) -> None:
        self.retrieval = retrieval
        self.planner = planner
        self.answer_generator = answer_generator

    def run(self, question: str) -> dict:
        if not isinstance(question, str) or not question.strip() or len(question) > 2000:
            raise ValueError("question must be a non-empty string of at most 2000 characters")
        question = question.strip()
        planned = self.planner.plan(question, domain_schema=self.retrieval.get_schema())
        if isinstance(planned, Mapping) and planned.get("question") != question:
            raise ValueError("planner must preserve the original question exactly")
        if isinstance(planned, SemanticRetrievalRequest) and planned.question != question:
            raise ValueError("planner must preserve the original question exactly")
        plan = SemanticRetrievalRequest.from_value(planned)
        evidence_package = self.retrieval.retrieve(plan)
        answer = self.answer_generator.answer(question, evidence_package=evidence_package)
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("answer generator must return a non-empty string")
        return PipelineResult(
            schema_version=PIPELINE_SCHEMA_VERSION,
            domain=self.retrieval.spec.domain_id,
            question=question,
            query_plan=plan.to_dict(),
            retrieval=evidence_package,
            answer=answer.strip(),
        ).to_dict()
