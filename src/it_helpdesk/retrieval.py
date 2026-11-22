"""Small, inspectable Adapt bridge. No changes to the original retrieval algorithms."""

import csv
import hashlib
import json
import os
import re
import time
import uuid
from dataclasses import asdict
from pathlib import Path

from domain_config import DomainSpec
from embedding_encoder import BgeM3Config, BgeM3EmbeddingEncoder, FakeEmbeddingEncoder
from generic_graph import GenericGraphAdapter, GraphEdge
from knowledge_adapter import KnowledgeRecord, KnowledgeVectorRetriever, build_knowledge_index
from pipeline import RetrievalPipeline
from semantic_request import SemanticRetrievalRequest

from it_helpdesk.answer_grounding import retrieval_assessment
from it_helpdesk.business_flows import BusinessFlowReader, assemble_search_hits, validate_filters
from it_helpdesk.config import Settings, project_root
from it_helpdesk.contracts import DomainError
from it_helpdesk.embedding import BgeSmallCpuEncoder
from it_helpdesk.evidence import adoption_counts
from it_helpdesk.ingestion import (
    CORPUS_TEMPLATE_VERSION,
    DEFAULT_CHUNK_POLICY,
    SPLITTER_VERSION,
    manual_records,
)
from it_helpdesk.manual_parser import PARSER_VERSION, read_manuals


class ManualAdapter:
    source_kind = "manual"
    template_version = CORPUS_TEMPLATE_VERSION

    def load(self, path, *, domain, on_error="raise"):
        records = [
            KnowledgeRecord.from_record(json.loads(line)) for line in Path(path).read_text().splitlines()
        ]
        return records, []


def encoder_for(settings: Settings):
    if settings.embedding_backend == "fake":
        return FakeEmbeddingEncoder()
    if settings.embedding_backend == "bge-cpu":
        return BgeM3EmbeddingEncoder(BgeM3Config(device="cpu", use_fp16=False, batch_size=1))
    if settings.embedding_backend == "bge-small-cpu":
        return BgeSmallCpuEncoder(
            settings.embedding_model_path,
            max_length=settings.embedding_max_length,
            threads=settings.embedding_cpu_threads,
        )
    raise ValueError("Supported embedding backends: fake, bge-cpu, bge-small-cpu")


BUILD_SCHEMA = "independent-sources-v1"


def source_paths() -> dict[str, Path]:
    root = project_root()
    return {
        "corpus": root / "data/corpus/manuals",
        "graph": root / "data/graph/relations.jsonl",
        "domain": root / "data/domains/it.toml",
    }


def source_hashes() -> dict[str, str]:
    def fingerprint(path):
        if not path.is_dir():
            return hashlib.sha256(path.read_bytes()).hexdigest()
        entries = [
            (str(file.relative_to(path)), hashlib.sha256(file.read_bytes()).hexdigest())
            for file in sorted(path.rglob("*.md"))
        ]
        return hashlib.sha256(json.dumps(entries, ensure_ascii=False).encode()).hexdigest()

    return {name: fingerprint(path) for name, path in source_paths().items()}


def read_source(path: Path) -> list[dict]:
    if path.is_dir():
        return read_manuals(path)
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    ids = [r["fact_id"] for r in records]
    if not records or len(ids) != len(set(ids)):
        raise ValueError("Source must contain records with unique fact_id values")
    for record in records:
        for field in ("fact_id", "source_id", "product", "published_at", "status"):
            if not isinstance(record[field], str) or not record[field].strip():
                raise ValueError(f"Invalid source field: {field}")
        if record["status"] not in {"active", "withdrawn"} or not isinstance(record["is_mock"], bool):
            raise ValueError("Invalid status or mock flag")
        for field in ("os", "client_version"):
            if record[field] is not None and not isinstance(record[field], str):
                raise ValueError(f"Invalid applicability: {field}")
    return records


def compile_corpus(facts: list[dict], directory: Path, *, encoder=None) -> int:
    """Compile scoped Markdown chunks; graph relations never enter this collection."""
    records = [
        record
        for line, fact in enumerate(facts, 1)
        for record in manual_records(
            fact,
            source_line=line,
            token_count=getattr(encoder, "count_tokens", None),
            max_tokens=getattr(encoder, "max_length", None),
        )
    ]
    ids = [record.id for record in records]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate chunk IDs")
    (directory / "chunks.jsonl").write_text(
        "".join(json.dumps(asdict(record), ensure_ascii=False) + "\n" for record in records), encoding="utf-8"
    )
    units = {}
    for record in records:
        meta = record.metadata
        units.setdefault(
            meta["flow_id"],
            {
                "flow_id": meta["flow_id"],
                "title": meta["flow_title"],
                "parent_id": meta["parent_id"],
                "section_ids": meta["flow_section_ids"],
                "evidence_ids": meta["flow_evidence_ids"],
                "derived_by": meta["flow_grouping"],
                "source_heading_line": meta["source_heading_line"],
                "scope": {key: meta[key] for key in ("product", "os", "client_version", "status")},
            },
        )
    (directory / "business-units.json").write_text(
        json.dumps(list(units.values()), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return len(records)


def compile_graph(relations: list[dict], directory: Path) -> None:
    """Only independently maintained relation records enter the graph."""
    sidecar = {}
    with (directory / "graph.tsv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
        writer.writerow(["subject", "predicate", "object", "group"])
        for line, relation in enumerate(relations, 2):
            values = [relation[k] for k in ("subject", "predicate", "object", "group")]
            if any(not isinstance(v, str) or not v.strip() or any(c in v for c in "\t\r\n") for v in values):
                raise ValueError("Graph terms must be nonempty single-line strings")
            if not isinstance(relation["source"], str) or not relation["source"].startswith("synthetic://"):
                raise ValueError("Graph sources must identify a synthetic source")
            edge = GraphEdge(*values, (line,), "it_helpdesk")
            if edge.edge_id in sidecar:
                raise ValueError("Duplicate graph triple; merge provenance explicitly before indexing")
            writer.writerow(values)
            sidecar[edge.edge_id] = {
                **relation,
                "source_collection": "graph",
                "fact_ids": [relation["fact_id"]],
                "source_location": f"data/graph/relations.jsonl:{line - 1}",
            }
    (directory / "sidecar.json").write_text(json.dumps(sidecar, ensure_ascii=False), encoding="utf-8")


def build_index(settings: Settings) -> dict:
    settings.initialize()
    started = time.perf_counter()
    encoder = encoder_for(settings)
    directory = settings.app_data_dir / "indexes" / uuid.uuid4().hex
    directory.mkdir(parents=True)
    hashes = source_hashes()
    paths = source_paths()
    corpus = read_source(paths["corpus"])
    relations = read_source(paths["graph"])
    chunk_count = compile_corpus(corpus, directory, encoder=encoder)
    compile_graph(relations, directory)
    build_knowledge_index(
        directory / "vector",
        encoder=encoder,
        sources={"manual": directory / "chunks.jsonl"},
        adapters={"manual": ManualAdapter()},
        domain="it_helpdesk",
    )
    manifest = {
        "build_schema": BUILD_SCHEMA,
        "source_hashes": hashes,
        "backend": settings.embedding_backend,
        "corpus_count": len(corpus),
        "chunk_count": chunk_count,
        "chunk_policy": DEFAULT_CHUNK_POLICY.to_dict(),
        "graph_count": len(relations),
        "splitter_version": SPLITTER_VERSION,
        "corpus_template_version": CORPUS_TEMPLATE_VERSION,
        "parser_version": PARSER_VERSION,
        "encoder": {
            "model_id": encoder.model_id,
            "revision": encoder.revision,
            "dimension": encoder.dimension,
            "encoding_config": dict(getattr(encoder, "encoding_config", {})),
        },
        "encoding_stats": dict(getattr(encoder, "stats", {})),
    }
    (directory / "it-manifest.json").write_text(json.dumps(manifest))
    if source_hashes() != hashes:
        raise ValueError("Sources changed during build; retry build-index")
    # Validate complete candidate before publishing; every request keeps its index instance/version.
    KnowledgeService(settings, directory=directory, encoder=encoder)
    manifest["build_seconds"] = round(time.perf_counter() - started, 3)
    (directory / "it-manifest.json").write_text(json.dumps(manifest))
    pointer = settings.app_data_dir / f".index-{uuid.uuid4().hex}.tmp"
    pointer.write_text(json.dumps({"directory": directory.name}))
    os.replace(pointer, settings.app_data_dir / "current-index.json")
    return manifest


def applicable(meta: dict, filters: dict) -> bool:
    return meta.get("status") == "active" and all(
        meta.get(k) in {None, v} for k, v in filters.items() if v is not None
    )


class FilteredVector:
    def __init__(self, base, filters):
        self.base, self.filters = base, filters
        self.index = base.index

    def search(self, question, *, semantic_query="", limit=8):
        # Exhaustive candidates are affordable for this tiny dataset. Filter before final Top-K.
        return [
            h
            for h in self.base.search(question, semantic_query=semantic_query, limit=len(self.index.records))
            if applicable(h.record.metadata, self.filters)
        ][:limit]


class FilteredGraph:
    def __init__(self, base, sidecar, filters):
        self.base, self.sidecar, self.filters = base, sidecar, filters
        self.graph, self.matcher = base.graph, base.matcher

    def get_schema(self):
        return self.base.get_schema()

    def retrieve(self, request):
        result = self.base.retrieve(request)
        result["facts"] = [
            f
            for f in result["facts"]
            if all(applicable(self.sidecar.get(edge_id, {}), self.filters) for edge_id in f["path_edge_ids"])
        ]
        return result


class KnowledgeService:
    def __init__(self, settings: Settings, directory: Path | None = None, *, encoder=None):
        self.settings = settings
        if directory is None:
            pointer = json.loads((settings.app_data_dir / "current-index.json").read_text())
            directory = settings.app_data_dir / "indexes" / pointer["directory"]
        self.directory = directory
        self.manifest = json.loads((directory / "it-manifest.json").read_text())
        if (
            self.manifest.get("build_schema") != BUILD_SCHEMA
            or self.manifest.get("corpus_template_version") != CORPUS_TEMPLATE_VERSION
            or self.manifest.get("parser_version") != PARSER_VERSION
            or self.manifest.get("splitter_version") != SPLITTER_VERSION
            or self.manifest.get("chunk_policy") != DEFAULT_CHUNK_POLICY.to_dict()
            or self.manifest.get("source_hashes") != source_hashes()
            or self.manifest["backend"] != settings.embedding_backend
        ):
            raise ValueError("Index incompatible with current source/encoder; run build-index")
        self.spec = DomainSpec.from_toml(project_root() / "data/domains/it.toml")
        self.sidecar = json.loads((directory / "sidecar.json").read_text())
        self.graph = GenericGraphAdapter(directory / "graph.tsv", self.spec, max_entities=32)
        self.encoder = encoder if encoder is not None else encoder_for(settings)
        self.vector = KnowledgeVectorRetriever.load_sources(
            directory / "vector",
            encoder=self.encoder,
            sources={"manual": directory / "chunks.jsonl"},
            adapters={"manual": ManualAdapter()},
            domain="it_helpdesk",
        )

    def flow_reader(self):
        return BusinessFlowReader(
            self.vector.index.records,
            json.loads((self.directory / "business-units.json").read_text()),
            self.directory.name,
            self.settings.flow_max_response_chars,
        )

    def get_business_flow(self, flow_id: str, index_version: str, filters: dict | None = None) -> dict:
        if source_hashes() != self.manifest["source_hashes"]:
            raise DomainError("SOURCE_CHANGED")
        return self.flow_reader().read(flow_id, index_version, filters)

    def search(
        self, query: str, filters: dict | None = None, limit: int = 5, plan: dict | None = None
    ) -> dict:
        if source_hashes() != self.manifest["source_hashes"]:
            raise ValueError("Source changed; rebuild index")
        filters = validate_filters(filters)
        if type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError("Invalid filters or limit")
        warning = None
        if plan is None:
            # Explicit offline linker, not advertised as model planning.
            entities = sorted(self.graph.graph.entities, key=len, reverse=True)
            candidates = []
            for entity in entities:
                match = re.search(re.escape(entity), query, re.IGNORECASE)
                if match:
                    candidates.append(
                        {
                            "mention": match.group(),
                            "canonical_name": entity,
                            "entity_type": "ERROR_CODE"
                            if re.fullmatch(r"[A-Za-z]\d+", entity)
                            else "COMPONENT",
                            "confidence": 1.0,
                        }
                    )
            plan = {
                "schema_version": "3.0",
                "question": query,
                "entities": candidates[:32],
                "intent": "troubleshoot",
                "graph_query": {},
                "semantic_query": "",
            }
            warning = "deterministic_entity_linker_not_llm_planner"
        try:
            validated = SemanticRetrievalRequest.from_value(plan)
            if validated.question != query.strip():
                raise ValueError("Original query must be preserved")
            validated.validate_entity_types(self.spec.entity_types)
            validated.validate_graph_schema(self.graph.get_schema())
        except (ValueError, TypeError):
            validated = SemanticRetrievalRequest.from_value(
                {
                    "schema_version": "3.0",
                    "question": query,
                    "entities": [],
                    "intent": "fallback",
                    "graph_query": {},
                }
            )
            warning = "invalid_plan_vector_only_fallback"
        pipeline = RetrievalPipeline(
            self.spec,
            graph=FilteredGraph(self.graph, self.sidecar, filters),
            vector=FilteredVector(self.vector, filters),
        )
        result = pipeline.retrieve(validated)
        # Adapt graph triples are structural. Restore the actual source text, conditions and mock flag.
        for evidence in result.get("evidence", []):
            if evidence["source_kind"] == "graph":
                path = [self.sidecar[edge_id] for edge_id in evidence["metadata"]["path_edge_ids"]]
                meta = self.sidecar[evidence["evidence_id"]]
                evidence["metadata"].update(meta)
                evidence["metadata"]["fact_ids"] = [part["fact_id"] for part in path]
                evidence["metadata"]["path_relations"] = path
                evidence["content"] = "；".join(
                    f"{part['subject']} → {part['predicate']} → {part['object']}" for part in path
                )
                evidence["source"] = meta["source"]
                evidence["is_mock"] = any(part["is_mock"] for part in path)
        selected, context, flows, entries, search_warnings = assemble_search_hits(
            result.get("evidence", []),
            self.flow_reader(),
            limit=limit,
            max_chars=self.spec.retrieval.max_context_chars,
        )
        candidate_count = len(result.get("evidence", []))
        result["evidence"] = selected
        result["context"] = context
        result["flows"] = flows
        result["flow_entries"] = entries
        result["operation"] = "search"
        result["warnings"] = list(dict.fromkeys([*result["warnings"], *search_warnings]))
        counts = adoption_counts(selected)
        for route in ("graph", "vector"):
            result["diagnostics"][route]["adopted_count"] = counts[route]
        for kind, source_counts in result["diagnostics"]["vector"].get("source_counts", {}).items():
            source_counts["adopted_count"] = sum(e["source_kind"] == kind for e in selected)
        result["diagnostics"]["flow_read"] = {"automatic": False, "entry_count": len(entries)}
        result["diagnostics"]["total"].update(
            adopted_count=len(selected),
            context_chars=len(context),
            limited=result["diagnostics"]["total"]["limited"]
            or bool(search_warnings)
            or len(selected) < candidate_count,
        )
        result["status"] = "mock_only" if result["evidence"] else "no_evidence"
        result["bridge"] = {
            "index_version": self.directory.name,
            "backend": self.settings.embedding_backend,
            "warning": warning,
            "filters": filters,
            "query": query,
            "semantic_quality_verified": False,
            "encoder": self.manifest.get("encoder", {}),
        }
        result["retrieval_assessment"] = retrieval_assessment({"ok": True, "data": result})
        return result
