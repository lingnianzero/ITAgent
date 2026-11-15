"""Configurable TSV graph adapter used by the generic pipeline.

The graph format is intentionally the same four-column export used by the
original tomato adapter: ``subject, predicate, object, group``.  The adapter
does not infer entities or intent; it executes the validated plan supplied by a
planner and applies the domain's explicit matching/traversal policy.
"""

from __future__ import annotations

import csv
import hashlib
import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from corpus_adapter import normalize, search_terms
from domain_config import DomainSpec


@dataclass(frozen=True)
class GraphEdge:
    subject: str
    predicate: str
    object: str
    group: str
    source_lines: tuple[int, ...]
    domain_id: str

    @property
    def edge_id(self) -> str:
        payload = json.dumps(
            [self.domain_id, self.subject, self.predicate, self.object, self.group],
            ensure_ascii=False,
        )
        return "kg_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]


class GraphStore:
    def __init__(self, path: str | Path, *, domain_id: str) -> None:
        self.path = Path(path).resolve()
        self.domain_id = domain_id
        self.version = hashlib.sha256(self.path.read_bytes()).hexdigest()
        rows: dict[tuple[str, str, str, str], list[int]] = {}
        with self.path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream, delimiter="\t")
            expected = ["subject", "predicate", "object", "group"]
            if reader.fieldnames != expected:
                raise ValueError(f"{self.path}: TSV header must be {expected}")
            for row in reader:
                if None in row or any(not isinstance(row.get(key), str) or not row[key].strip() for key in expected):
                    raise ValueError(f"{self.path}:{reader.line_num}: missing, empty, or extra TSV fields")
                if any("\n" in row[key] or "\r" in row[key] for key in expected):
                    raise ValueError(f"{self.path}:{reader.line_num}: multiline TSV fields are unsupported")
                key = tuple(row[field].strip() for field in expected)
                rows.setdefault(key, []).append(reader.line_num)
        self.edges = tuple(GraphEdge(*key, tuple(lines), domain_id) for key, lines in rows.items())
        if not self.edges:
            raise ValueError(f"{self.path}: graph contains no edges")
        outgoing: dict[str, list[GraphEdge]] = defaultdict(list)
        incoming: dict[str, list[GraphEdge]] = defaultdict(list)
        for edge in self.edges:
            outgoing[edge.subject].append(edge)
            incoming[edge.object].append(edge)
        self.outgoing = {key: tuple(value) for key, value in outgoing.items()}
        self.incoming = {key: tuple(value) for key, value in incoming.items()}
        self.entities = frozenset(outgoing) | frozenset(incoming)
        self.groups = frozenset(edge.group for edge in self.edges)
        self.predicates = frozenset(edge.predicate for edge in self.edges)

    def get_neighbors(self, entity: str, *, direction: str = "both") -> tuple[GraphEdge, ...]:
        if direction not in {"both", "outgoing", "incoming"}:
            raise ValueError("direction must be both, outgoing, or incoming")
        edges: tuple[GraphEdge, ...] = ()
        if direction in {"both", "outgoing"}:
            edges += self.outgoing.get(entity, ())
        if direction in {"both", "incoming"}:
            edges += self.incoming.get(entity, ())
        return tuple(dict.fromkeys(edges))


class EntityMatcher:
    def __init__(self, graph: GraphStore, policy: DomainSpec) -> None:
        self.graph = graph
        self.policy = policy.graph
        self.names: dict[str, set[str]] = defaultdict(set)
        self.aliases: dict[str, set[str]] = defaultdict(set)
        for entity in graph.entities:
            self.names[normalize(entity)].add(entity)
        for edge in graph.edges:
            if edge.predicate in self.policy.alias_predicates:
                self.aliases[normalize(edge.subject)].add(edge.object)
                self.aliases[normalize(edge.object)].add(edge.subject)
        for alias, targets in self.policy.aliases.items():
            if any(target not in graph.entities for target in targets):
                raise ValueError(f"configured alias target is not in graph: {alias}")
            self.aliases[normalize(alias)].update(targets)

    def _variants(self, term: str) -> list[str]:
        result = [term]
        for prefix in self.policy.name_prefixes:
            normalized = normalize(prefix)
            if term.startswith(normalized) and len(term) > len(normalized):
                result.append(term[len(normalized):])
            else:
                result.append(normalized + term)
        return list(dict.fromkeys(result))

    def find(self, keywords: Sequence[str], *, match_mode: str = "exact", expand_aliases: bool = True,
             expand_name_variants: bool = True) -> list[dict]:
        if match_mode not in {"exact", "contains"}:
            raise ValueError("match_mode must be exact or contains")
        matches: dict[str, dict] = {}
        for keyword in keywords:
            term = normalize(keyword)
            terms = self._variants(term) if expand_name_variants else [term]
            candidates: list[tuple[str, str]] = []
            for candidate_term in terms:
                candidates.extend((entity, "name" if candidate_term == term else "name_variant")
                                  for entity in sorted(self.names.get(candidate_term, ())))
                if expand_aliases:
                    candidates.extend((entity, "alias") for entity in sorted(self.aliases.get(candidate_term, ())))
            if match_mode == "contains":
                candidates.extend((entity, "contains") for name in sorted(self.names)
                                  if term in name for entity in sorted(self.names[name]))
            visited: set[str] = set()
            while candidates:
                entity, kind = candidates.pop(0)
                if entity in visited:
                    continue
                visited.add(entity)
                match = matches.setdefault(entity, {"entity": entity, "matched_keywords": [], "match_type": kind})
                if keyword not in match["matched_keywords"]:
                    match["matched_keywords"].append(keyword)
                if expand_aliases:
                    candidates.extend((target, "alias") for target in sorted(self.aliases.get(normalize(entity), ())))
                if expand_name_variants:
                    candidates.extend((target, "name_variant") for variant in self._variants(normalize(entity))[1:]
                                      for target in sorted(self.names.get(variant, ())))
        return list(matches.values())


class GenericGraphAdapter:
    """GraphRetriever implementation driven entirely by :class:`DomainSpec`."""

    def __init__(self, path: str | Path, spec: DomainSpec, *, max_entities: int = 8) -> None:
        if type(max_entities) is not int or max_entities < 1:
            raise ValueError("max_entities must be a positive integer")
        self.spec = spec
        self.graph = GraphStore(path, domain_id=spec.domain_id)
        version_payload = self.graph.version + json.dumps(spec.to_dict(), ensure_ascii=False, sort_keys=True)
        self.graph.version = hashlib.sha256(version_payload.encode("utf-8")).hexdigest()
        self.matcher = EntityMatcher(self.graph, spec)
        self.max_entities = max_entities

    def get_schema(self) -> dict:
        return {
            "schema_version": "generic-1.0",
            "domain": self.spec.domain_id,
            "relation_groups": [
                {
                    "name": group,
                    "label": self.spec.graph.group_labels.get(group, group),
                    "predicates": sorted({edge.predicate for edge in self.graph.edges if edge.group == group}),
                }
                for group in sorted(self.graph.groups)
            ],
            "two_hop_bridge_predicates": sorted(self.spec.graph.bridge_predicates & self.graph.predicates),
            "capabilities": {"supports_two_hop": bool(self.spec.graph.bridge_predicates)},
        }

    @staticmethod
    def _request(value: Mapping) -> dict:
        if not isinstance(value, Mapping):
            raise ValueError("graph request must be an object")
        allowed = {"keywords", "relation_groups", "predicates", "direction", "max_hops", "match_mode",
                   "expand_aliases", "expand_name_variants", "question"}
        unknown = set(value) - allowed
        if unknown:
            raise ValueError(f"unknown graph request fields: {sorted(map(str, unknown))}")
        result = dict(value)
        result.setdefault("keywords", [])
        result.setdefault("relation_groups", [])
        result.setdefault("predicates", [])
        result.setdefault("direction", "both")
        result.setdefault("max_hops", 1)
        result.setdefault("match_mode", "exact")
        result.setdefault("expand_aliases", True)
        result.setdefault("expand_name_variants", True)
        for name in ("keywords", "relation_groups", "predicates"):
            values = result[name]
            if isinstance(values, str | bytes) or not isinstance(values, Sequence) or len(values) > 64 or any(
                not isinstance(item, str) or not item.strip() or len(item) > 128 for item in values
            ):
                raise ValueError(f"{name} must be a list of non-empty strings")
            result[name] = list(dict.fromkeys(item.strip() for item in values))
        if result["direction"] not in {"both", "incoming", "outgoing"}:
            raise ValueError("direction must be both, incoming, or outgoing")
        if type(result["max_hops"]) is not int or result["max_hops"] not in {1, 2}:
            raise ValueError("max_hops must be 1 or 2")
        if result["match_mode"] not in {"exact", "contains"}:
            raise ValueError("match_mode must be exact or contains")
        for name in ("expand_aliases", "expand_name_variants"):
            if not isinstance(result[name], bool):
                raise ValueError(f"{name} must be boolean")
        if "question" in result and (not isinstance(result["question"], str) or len(result["question"]) > 2000):
            raise ValueError("question must be a string of at most 2000 characters")
        return result

    def retrieve(self, request: Mapping) -> dict:
        request = self._request(request)
        if request["max_hops"] == 2 and not self.spec.graph.bridge_predicates:
            raise ValueError("this domain does not configure two-hop graph traversal")
        selected_groups = set(request["relation_groups"])
        selected_predicates = set(request["predicates"])
        if not selected_groups <= self.graph.groups:
            raise ValueError(f"unknown relation groups: {sorted(selected_groups - self.graph.groups)}")
        if not selected_predicates <= self.graph.predicates:
            raise ValueError(f"unknown predicates: {sorted(selected_predicates - self.graph.predicates)}")
        all_matches = self.matcher.find(
            request["keywords"], match_mode=request["match_mode"],
            expand_aliases=request["expand_aliases"], expand_name_variants=request["expand_name_variants"],
        )
        matches = all_matches[: self.max_entities]
        matched_keywords = {keyword for match in all_matches for keyword in match["matched_keywords"]}
        unmatched = [keyword for keyword in request["keywords"] if keyword not in matched_keywords]

        def relevant(edge: GraphEdge) -> bool:
            return (not selected_groups or edge.group in selected_groups) and (
                not selected_predicates or edge.predicate in selected_predicates
            )

        query_terms = search_terms(" ".join((*request["keywords"], *request["predicates"])))
        trails: dict[str, tuple[float, tuple[GraphEdge, ...], str]] = {}

        def add_trail(path: tuple[GraphEdge, ...], seed: str, direct: bool) -> None:
            edge = path[-1]
            terms = search_terms(" ".join((edge.subject, edge.predicate, edge.object)))
            score = (10 if direct else 5) + min(sum(1 for term in query_terms if term in terms), 10)
            score += 2 if edge.subject == seed else 0
            previous = trails.get(edge.edge_id)
            if previous is None or score > previous[0]:
                trails[edge.edge_id] = (score, path, seed)

        for match in matches:
            seed = match["entity"]
            for edge in self.graph.get_neighbors(seed, direction=request["direction"]):
                if relevant(edge):
                    add_trail((edge,), seed, True)
                if request["max_hops"] != 2 or edge.predicate not in self.spec.graph.bridge_predicates:
                    continue
                neighbor = edge.object if edge.subject == seed else edge.subject
                adjacent = self.graph.get_neighbors(neighbor)
                if (
                    neighbor == seed
                    or neighbor in self.spec.graph.root_entities
                    or len(adjacent) > self.spec.graph.max_expansion_degree
                ):
                    continue
                for next_edge in self.graph.get_neighbors(neighbor, direction=request["direction"]):
                    if next_edge != edge and seed not in (next_edge.subject, next_edge.object) and relevant(next_edge):
                        add_trail((edge, next_edge), seed, False)
        ranked = sorted(trails.values(), key=lambda item: (-item[0], len(item[1]), item[1][-1].source_lines[0]))
        facts = []
        for score, path, seed in ranked:
            edge = path[-1]
            facts.append({
                "evidence_id": edge.edge_id, "subject": edge.subject, "predicate": edge.predicate,
                "object": edge.object, "group": edge.group,
                "group_label": self.spec.graph.group_labels.get(edge.group, edge.group),
                "source_file": self.graph.path.name, "source_lines": list(edge.source_lines),
                "source_kind": "graph", "original_source": None, "seed_entity": seed,
                "retrieval_hops": len(path), "matches_filters": relevant(edge),
                "path_edge_ids": [part.edge_id for part in path], "score": score,
            })
        return {
            "schema_version": "generic-1.0", "domain": self.spec.domain_id,
            "matched_entities": matches, "unmatched_keywords": unmatched, "facts": facts,
            "warnings": (["entity_limit"] if len(all_matches) > len(matches) else []),
            "diagnostics": {"graph_version": self.graph.version, "graph_entities": len(self.graph.entities),
                            "graph_edges": len(self.graph.edges), "candidate_facts": len(facts)},
        }
