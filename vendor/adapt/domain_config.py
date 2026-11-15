"""Domain-neutral configuration for the reusable retrieval pipeline.

Configuration is deliberately small and serialisable.  TOML is used by the
reference loader because it is part of the Python standard library; callers may
also construct :class:`DomainSpec` directly from a mapping.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

SUPPORTED_ANSWER_POLICY_RULES = frozenset({
    "evidence_only",
    "disclose_insufficient_evidence",
    "do_not_treat_mock_as_evidence",
    "do_not_invent_numeric_conditions",
})


def _mapping(value: object, label: str) -> Mapping:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be an object")
    return value


def _strict_keys(value: Mapping, allowed: set[str], label: str) -> None:
    unknown = set(value) - allowed
    if unknown:
        raise ValueError(f"unknown {label} fields: {sorted(map(str, unknown))}")


def _ordered_strings(value: object, label: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise ValueError(f"{label} must be a list of strings")
    values = [item.strip() for item in value if isinstance(item, str) and item.strip()]
    if len(values) != len(value):
        raise ValueError(f"{label} must be a list of non-empty strings")
    return tuple(dict.fromkeys(values))


def _strings(value: object, label: str) -> frozenset[str]:
    return frozenset(_ordered_strings(value, label))


@dataclass(frozen=True)
class GraphPolicy:
    """Domain-specific entity and traversal rules for a tabular graph."""

    alias_predicates: frozenset[str] = frozenset({"别名", "俗称", "又名"})
    aliases: dict[str, tuple[str, ...]] = field(default_factory=dict)
    name_prefixes: tuple[str, ...] = ()
    root_entities: frozenset[str] = frozenset()
    bridge_predicates: frozenset[str] = frozenset()
    max_expansion_degree: int = 40
    group_labels: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if type(self.max_expansion_degree) is not int or self.max_expansion_degree < 1:
            raise ValueError("graph.max_expansion_degree must be a positive integer")
        for name, values in (("alias_predicates", self.alias_predicates), ("root_entities", self.root_entities),
                              ("bridge_predicates", self.bridge_predicates), ("name_prefixes", self.name_prefixes)):
            if not all(isinstance(value, str) and value.strip() for value in values):
                raise ValueError(f"graph.{name} must contain non-empty strings")

    @classmethod
    def from_mapping(cls, value: Mapping | None) -> GraphPolicy:
        data = dict(value or {})
        _strict_keys(
            data,
            {
                "alias_predicates", "aliases", "name_prefixes", "root_entities",
                "bridge_predicates", "max_expansion_degree", "group_labels",
            },
            "graph",
        )
        aliases_value = data.get("aliases", {})
        if not isinstance(aliases_value, Mapping):
            raise ValueError("graph.aliases must be an object")
        aliases: dict[str, tuple[str, ...]] = {}
        for alias, targets in aliases_value.items():
            if not isinstance(alias, str) or not alias.strip():
                raise ValueError("graph alias names must be non-empty strings")
            aliases[alias.strip()] = _ordered_strings(targets, f"graph.aliases.{alias}")
        labels = _mapping(data.get("group_labels", {}), "graph.group_labels")
        if any(
            not isinstance(key, str) or not key.strip() or not isinstance(label, str) or not label.strip()
            for key, label in labels.items()
        ):
            raise ValueError("graph.group_labels must map non-empty strings to non-empty strings")
        prefixes = _ordered_strings(data.get("name_prefixes"), "graph.name_prefixes")
        return cls(
            alias_predicates=_strings(data.get("alias_predicates", ["别名", "俗称", "又名"]),
                                    "graph.alias_predicates"),
            aliases=aliases,
            name_prefixes=prefixes,
            root_entities=_strings(data.get("root_entities"), "graph.root_entities"),
            bridge_predicates=_strings(data.get("bridge_predicates"), "graph.bridge_predicates"),
            max_expansion_degree=data.get("max_expansion_degree", 40),
            group_labels={key.strip(): label.strip() for key, label in labels.items()},
        )


@dataclass(frozen=True)
class RetrievalPolicy:
    graph_candidates: int = 8
    vector_candidates: int = 8
    graph_quota: int = 8
    vector_quota: int = 8
    max_evidence: int = 16
    max_context_chars: int = 8000
    rrf_k: int = 60

    def __post_init__(self) -> None:
        for name in ("graph_candidates", "vector_candidates", "graph_quota", "vector_quota",
                     "max_evidence", "max_context_chars", "rrf_k"):
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(f"retrieval.{name} must be a positive integer")
        if self.max_context_chars < 512:
            raise ValueError("retrieval.max_context_chars must be at least 512")

    @classmethod
    def from_mapping(cls, value: Mapping | None) -> RetrievalPolicy:
        data = dict(value or {})
        _strict_keys(data, {
            "graph_candidates", "vector_candidates", "graph_quota", "vector_quota",
            "max_evidence", "max_context_chars", "rrf_k",
        }, "retrieval")
        return cls(**data)


@dataclass(frozen=True)
class DomainSpec:
    """Everything the generic pipeline needs to describe a domain."""

    domain_id: str
    display_name: str
    entity_types: frozenset[str]
    graph: GraphPolicy = field(default_factory=GraphPolicy)
    retrieval: RetrievalPolicy = field(default_factory=RetrievalPolicy)
    answer_policy: tuple[str, ...] = (
        "evidence_only", "disclose_insufficient_evidence", "do_not_invent_numeric_conditions",
    )
    metadata: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("domain_id", "display_name"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name).strip():
                raise ValueError(f"domain.{name} must be a non-empty string")
        if not self.entity_types:
            raise ValueError("domain.entity_types must not be empty")
        if not all(isinstance(item, str) and item.strip() for item in self.entity_types):
            raise ValueError("domain.entity_types must contain non-empty strings")
        unknown_rules = set(self.answer_policy) - SUPPORTED_ANSWER_POLICY_RULES
        if unknown_rules:
            raise ValueError(f"unsupported answer policy rules: {sorted(unknown_rules)}")

    @classmethod
    def from_mapping(cls, value: Mapping) -> DomainSpec:
        data = dict(_mapping(value, "domain configuration"))
        _strict_keys(data, {"domain", "graph", "retrieval", "answer_policy", "metadata"}, "configuration")
        domain = data.get("domain")
        if not isinstance(domain, Mapping):
            raise ValueError("domain configuration must contain a [domain] object")
        _strict_keys(domain, {"id", "display_name", "entity_types"}, "domain")
        graph = GraphPolicy.from_mapping(data.get("graph"))
        retrieval = RetrievalPolicy.from_mapping(data.get("retrieval"))
        policy = data.get("answer_policy", {})
        if isinstance(policy, Mapping):
            _strict_keys(policy, {"rules"}, "answer_policy")
            policy = policy.get("rules", ())
        answer_policy = _ordered_strings(policy, "answer_policy")
        if not answer_policy:
            answer_policy = cls.__dataclass_fields__["answer_policy"].default
        metadata = _mapping(data.get("metadata", {}), "metadata")
        return cls(
            domain_id=str(domain.get("id", "")).strip(),
            display_name=str(domain.get("display_name", domain.get("id", ""))).strip(),
            entity_types=_strings(domain.get("entity_types"), "domain.entity_types"),
            graph=graph,
            retrieval=retrieval,
            answer_policy=answer_policy,
            metadata=dict(metadata),
        )

    @classmethod
    def from_toml(cls, path: str | Path) -> DomainSpec:
        source = Path(path)
        with source.open("rb") as stream:
            return cls.from_mapping(tomllib.load(stream))

    def to_dict(self) -> dict:
        return {
            "domain": {"id": self.domain_id, "display_name": self.display_name,
                       "entity_types": sorted(self.entity_types)},
            "graph": {
                "alias_predicates": sorted(self.graph.alias_predicates),
                "aliases": {key: list(value) for key, value in self.graph.aliases.items()},
                "name_prefixes": list(self.graph.name_prefixes),
                "root_entities": sorted(self.graph.root_entities),
                "bridge_predicates": sorted(self.graph.bridge_predicates),
                "max_expansion_degree": self.graph.max_expansion_degree,
                "group_labels": dict(self.graph.group_labels),
            },
            "retrieval": {
                name: getattr(self.retrieval, name)
                for name in ("graph_candidates", "vector_candidates", "graph_quota", "vector_quota",
                             "max_evidence", "max_context_chars", "rrf_k")
            },
            "answer_policy": {"rules": list(self.answer_policy)},
            "metadata": dict(self.metadata),
        }
