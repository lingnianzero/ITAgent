"""Strict schema-3.0 contract for the upstream LLM query-planning call."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields

SCHEMA_VERSION = "3.0"
ENTITY_TYPES = {
    "DISEASE", "SYMPTOM", "PEST", "CHEMICAL", "NUTRIENT", "CULTIVAR",
    "ENVIRONMENT", "CULTIVATION", "PLANT_PART", "ORGANISM", "OTHER",
}


def _strict_mapping(value: object, model: type, label: str) -> Mapping:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be a JSON object")
    allowed = {item.name for item in fields(model)}
    unknown = set(value) - allowed
    if unknown:
        raise ValueError(f"unknown {label} fields: {sorted(map(str, unknown))}")
    return value


@dataclass(frozen=True)
class EntityCandidate:
    mention: str
    entity_type: str
    canonical_name: str
    confidence: float

    def __post_init__(self) -> None:
        for name in ("mention", "canonical_name"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip() or len(value) > 128:
                raise ValueError(f"{name} must be a non-empty string of at most 128 characters")
            object.__setattr__(self, name, value.strip())
        if not isinstance(self.entity_type, str) or not self.entity_type.strip() or len(self.entity_type) > 64:
            raise ValueError("entity_type must be a non-empty string of at most 64 characters")
        object.__setattr__(self, "entity_type", self.entity_type.strip())
        if isinstance(self.confidence, bool) or not isinstance(self.confidence, int | float):
            raise ValueError("confidence must be a number")
        if not 0 <= float(self.confidence) <= 1:
            raise ValueError("confidence must be between 0 and 1")
        object.__setattr__(self, "confidence", float(self.confidence))

    @classmethod
    def from_value(cls, value: object) -> EntityCandidate:
        return cls(**_strict_mapping(value, cls, "entity"))


@dataclass(frozen=True)
class GraphQuery:
    relation_groups: tuple[str, ...] = ()
    predicates: tuple[str, ...] = ()
    direction: str = "both"
    max_hops: int = 1

    def __post_init__(self) -> None:
        for name in ("relation_groups", "predicates"):
            values = getattr(self, name)
            if not isinstance(values, list | tuple) or len(values) > 64 or any(
                not isinstance(value, str) or not value.strip() or len(value) > 128 for value in values
            ):
                raise ValueError(f"{name} must be a list of non-empty strings")
            object.__setattr__(self, name, tuple(dict.fromkeys(value.strip() for value in values)))
        if self.direction not in {"both", "outgoing", "incoming"}:
            raise ValueError("direction must be both, outgoing, or incoming")
        if type(self.max_hops) is not int or self.max_hops not in {1, 2}:
            raise ValueError("max_hops must be 1 or 2")

    @classmethod
    def from_value(cls, value: object) -> GraphQuery:
        return cls(**_strict_mapping(value, cls, "graph_query"))


@dataclass(frozen=True)
class SemanticRetrievalRequest:
    schema_version: str
    question: str
    entities: tuple[EntityCandidate, ...]
    intent: str
    graph_query: GraphQuery
    semantic_query: str = ""

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"schema_version must be {SCHEMA_VERSION}")
        if not isinstance(self.question, str) or not self.question.strip() or len(self.question) > 2000:
            raise ValueError("question must be a non-empty string of at most 2000 characters")
        object.__setattr__(self, "question", self.question.strip())
        if not isinstance(self.entities, list | tuple) or len(self.entities) > 32 or any(
            not isinstance(item, EntityCandidate) for item in self.entities
        ):
            raise ValueError("entities must be a list of EntityCandidate values")
        object.__setattr__(self, "entities", tuple(self.entities))
        for item in self.entities:
            if item.mention not in self.question:
                raise ValueError(f"entity mention does not occur in question: {item.mention}")
        if not isinstance(self.intent, str) or not self.intent.strip() or len(self.intent) > 64:
            raise ValueError("intent must be a non-empty string of at most 64 characters")
        object.__setattr__(self, "intent", self.intent.strip())
        if not isinstance(self.graph_query, GraphQuery):
            raise ValueError("graph_query must be a GraphQuery")
        if not isinstance(self.semantic_query, str) or len(self.semantic_query) > 2000:
            raise ValueError("semantic_query must be a string of at most 2000 characters")
        object.__setattr__(self, "semantic_query", self.semantic_query.strip())

    @classmethod
    def from_value(cls, value: object) -> SemanticRetrievalRequest:
        if isinstance(value, cls):
            return value
        data = dict(_strict_mapping(value, cls, "request"))
        missing = {"schema_version", "question", "entities", "intent", "graph_query"} - set(data)
        if missing:
            raise ValueError(f"missing request fields: {sorted(missing)}")
        if "entities" not in data or not isinstance(data["entities"], list):
            raise ValueError("entities must be a JSON array")
        data["entities"] = tuple(EntityCandidate.from_value(item) for item in data["entities"])
        if "graph_query" not in data:
            raise ValueError("graph_query is required")
        data["graph_query"] = GraphQuery.from_value(data["graph_query"])
        return cls(**data)

    @classmethod
    def from_json(cls, text: str) -> SemanticRetrievalRequest:
        if not isinstance(text, str):
            raise ValueError("LLM output must be JSON text")
        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid LLM JSON at line {exc.lineno}, column {exc.colno}") from exc
        return cls.from_value(value)

    def validate_graph_schema(self, schema: Mapping) -> None:
        groups = {item["name"] for item in schema.get("relation_groups", [])}
        predicates = {predicate for item in schema.get("relation_groups", []) for predicate in item["predicates"]}
        unknown_groups = set(self.graph_query.relation_groups) - groups
        unknown_predicates = set(self.graph_query.predicates) - predicates
        if unknown_groups:
            raise ValueError(f"unknown relation_groups: {sorted(unknown_groups)}")
        if unknown_predicates:
            raise ValueError(f"unknown predicates: {sorted(unknown_predicates)}")

    def validate_entity_types(self, allowed_types: set[str] | frozenset[str]) -> None:
        unknown = {item.entity_type for item in self.entities} - set(allowed_types)
        if unknown:
            raise ValueError(f"unknown entity types for domain: {sorted(unknown)}")

    def to_dict(self) -> dict:
        value = asdict(self)
        value["entities"] = [asdict(item) for item in self.entities]
        value["graph_query"]["relation_groups"] = list(self.graph_query.relation_groups)
        value["graph_query"]["predicates"] = list(self.graph_query.predicates)
        return value


def link_entities(request: SemanticRetrievalRequest, adapter: object) -> tuple[list[dict], list[dict]]:
    """Verify canonical candidates, then fall back to the literal mention."""
    linked: list[dict] = []
    unmatched: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for candidate in request.entities:
        matches = adapter.matcher.find([candidate.canonical_name])
        linked_from = "canonical_name"
        if not matches:
            matches = adapter.matcher.find([candidate.mention])
            linked_from = "mention"
        if not matches:
            unmatched.append({
                "mention": candidate.mention,
                "canonical_name": candidate.canonical_name,
                "entity_type": candidate.entity_type,
                "confidence": candidate.confidence,
            })
            continue
        for match in matches:
            key = (candidate.mention, match["entity"])
            if key in seen:
                continue
            seen.add(key)
            linked.append({
                "mention": candidate.mention,
                "canonical_candidate": candidate.canonical_name,
                "entity": match["entity"],
                "entity_type": candidate.entity_type,
                "confidence": candidate.confidence,
                "linked_from": linked_from,
                "match_type": match["match_type"],
            })
    return linked, unmatched
