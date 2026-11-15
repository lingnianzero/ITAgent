"""Small, inspectable Adapt bridge. No changes to the original retrieval algorithms."""

import hashlib
import json
import os
import re
import uuid
from dataclasses import asdict
from pathlib import Path

from domain_config import DomainSpec
from embedding_encoder import BgeM3Config, BgeM3EmbeddingEncoder, FakeEmbeddingEncoder
from generic_graph import GenericGraphAdapter
from knowledge_adapter import KnowledgeRecord, KnowledgeVectorRetriever, build_knowledge_index
from pipeline import RetrievalPipeline
from semantic_request import SemanticRetrievalRequest

from it_helpdesk.config import Settings, project_root


class ManualAdapter:
    source_kind = "manual"
    template_version = "it-section-v1"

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
    raise ValueError("Supported embedding backends: fake, bge-cpu (optional dependencies required)")


def facts_path() -> Path:
    return project_root() / "data/facts/helpdesk.jsonl"


def source_hash() -> str:
    return hashlib.sha256(facts_path().read_bytes()).hexdigest()


def build_index(settings: Settings) -> dict:
    settings.initialize()
    directory = settings.app_data_dir / "indexes" / uuid.uuid4().hex
    directory.mkdir(parents=True)
    facts = [json.loads(line) for line in facts_path().read_text().splitlines()]
    records, graph, sidecar = [], ["subject\tpredicate\tobject\tgroup"], {}
    for fact in facts:
        fid = fact["fact_id"]
        content = (
            f"# {fact['title']}\n适用系统：{fact['os'] or '通用'}；客户端版本："
            f"{fact['client_version'] or '通用'}；状态：{fact['status']}\n{fact['text']}"
        )
        meta = {
            **fact,
            "chunk_id": f"{fid}:section",
            "parent_id": fact["source_id"],
            "section": "处理说明",
            "fact_ids": [fid],
            "splitter_version": "it-section-v1",
            "content_hash": hashlib.sha256(content.encode()).hexdigest(),
        }
        record = KnowledgeRecord(
            id=f"manual:{fid}",
            source_kind="manual",
            retrieval_text=content,
            content=content,
            source=f"synthetic://{fact['source_id']}#处理说明",
            domain="it_helpdesk",
            is_mock=True,
            metadata=meta,
            payload=fact,
        )
        records.append(asdict(record))
        graph.append(f"{fact['entity']}\t处理建议\t{fid}\tCONTROL")
        sidecar[fid] = meta
    (directory / "chunks.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records)
    )
    (directory / "graph.tsv").write_text("\n".join(graph) + "\n")
    (directory / "sidecar.json").write_text(json.dumps(sidecar, ensure_ascii=False))
    build_knowledge_index(
        directory / "vector",
        encoder=encoder_for(settings),
        sources={"manual": directory / "chunks.jsonl"},
        adapters={"manual": ManualAdapter()},
        domain="it_helpdesk",
    )
    manifest = {
        "source_hash": source_hash(),
        "backend": settings.embedding_backend,
        "count": len(facts),
        "splitter_version": "it-section-v1",
    }
    (directory / "it-manifest.json").write_text(json.dumps(manifest))
    # Validate complete candidate before publishing; every request keeps its index instance/version.
    KnowledgeService(settings, directory=directory)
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
            f for f in result["facts"] if applicable(self.sidecar.get(f["object"], {}), self.filters)
        ]
        return result


class KnowledgeService:
    def __init__(self, settings: Settings, directory: Path | None = None):
        self.settings = settings
        if directory is None:
            pointer = json.loads((settings.app_data_dir / "current-index.json").read_text())
            directory = settings.app_data_dir / "indexes" / pointer["directory"]
        self.directory = directory
        self.manifest = json.loads((directory / "it-manifest.json").read_text())
        if (
            self.manifest["source_hash"] != source_hash()
            or self.manifest["backend"] != settings.embedding_backend
        ):
            raise ValueError("Index incompatible with current source/encoder; run build-index")
        self.spec = DomainSpec.from_toml(project_root() / "data/domains/it.toml")
        self.sidecar = json.loads((directory / "sidecar.json").read_text())
        self.graph = GenericGraphAdapter(directory / "graph.tsv", self.spec, max_entities=32)
        self.vector = KnowledgeVectorRetriever.load_sources(
            directory / "vector",
            encoder=encoder_for(settings),
            sources={"manual": directory / "chunks.jsonl"},
            adapters={"manual": ManualAdapter()},
            domain="it_helpdesk",
        )

    def search(
        self, query: str, filters: dict | None = None, limit: int = 5, plan: dict | None = None
    ) -> dict:
        if source_hash() != self.manifest["source_hash"]:
            raise ValueError("Source changed; rebuild index")
        filters = filters or {}
        if set(filters) - {"os", "client_version", "product"} or not 1 <= limit <= 10:
            raise ValueError("Invalid filters or limit")
        if any(v is not None and not isinstance(v, str) for v in filters.values()):
            raise ValueError("Filter values must be strings")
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
                            "entity_type": "ERROR_CODE",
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
                meta = self.sidecar[evidence["metadata"]["object"]]
                evidence["metadata"].update(meta)
                evidence["content"] += "\n" + meta["text"]
                evidence["source"] = f"synthetic://{meta['source_id']}#处理说明"
                evidence["is_mock"] = True
        result["evidence"] = result.get("evidence", [])[:limit]
        # Reassemble context from precisely the evidence exposed by this tool, after restoring metadata.
        result["context"] = "\n\n".join(
            f"[{e['evidence_id']}] {e['content']}\n适用条件：{json.dumps(e['metadata'], ensure_ascii=False)}"
            for e in result["evidence"]
        )
        result["status"] = "mock_only" if result["evidence"] else "no_evidence"
        result["bridge"] = {
            "index_version": self.directory.name,
            "backend": self.settings.embedding_backend,
            "warning": warning,
            "filters": filters,
            "query": query,
            "semantic_quality_verified": False,
        }
        return result
