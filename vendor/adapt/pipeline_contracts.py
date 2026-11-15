"""Stable, domain-neutral extension points for planning, retrieval, and answering."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol, runtime_checkable

from knowledge_adapter import KnowledgeHit
from semantic_request import SemanticRetrievalRequest


@runtime_checkable
class QueryPlanner(Protocol):
    """Turn a user question and a domain schema into a validated-plan candidate."""

    def plan(self, question: str, *, domain_schema: Mapping) -> SemanticRetrievalRequest | Mapping: ...


@runtime_checkable
class AnswerGenerator(Protocol):
    """Generate a final answer from a complete, attributed evidence package."""

    def answer(self, question: str, *, evidence_package: Mapping) -> str: ...


@runtime_checkable
class GraphRetriever(Protocol):
    graph: object
    matcher: object

    def get_schema(self) -> Mapping: ...

    def retrieve(self, request: Mapping) -> Mapping: ...


@runtime_checkable
class VectorRetriever(Protocol):
    index: object

    def search(self, question: str, *, semantic_query: str = "", limit: int = 8) -> Sequence[KnowledgeHit]: ...
