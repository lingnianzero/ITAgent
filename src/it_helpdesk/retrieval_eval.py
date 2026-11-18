"""Small manually authored retrieval checks; no LLM calls or generated labels."""

import hashlib
import json
import resource
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path

from it_helpdesk.config import Settings
from it_helpdesk.retrieval import FilteredVector, KnowledgeService, applicable


def evaluate(
    settings: Settings, cases_path: Path, *, allow_fake: bool = False, without_product: bool = False
) -> dict:
    cases = [json.loads(line) for line in cases_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not cases or len({c["id"] for c in cases}) != len(cases):
        raise ValueError("Evaluation cases must have unique IDs")
    for case in cases:
        if (
            not isinstance(case.get("query"), str)
            or not case["query"].strip()
            or case.get("split") not in {"dev", "holdout"}
            or not isinstance(case.get("expected_flow_ids"), list)
            or not case["expected_flow_ids"]
            or not all(isinstance(x, str) and x for x in case["expected_flow_ids"])
        ):
            raise ValueError("Invalid evaluation case")
    report = {
        "created_at": datetime.now(UTC).isoformat(),
        "backend": settings.embedding_backend,
        "filter_mode": "without_product" if without_product else "provided",
        "cases_sha256": hashlib.sha256(cases_path.read_bytes()).hexdigest(),
        "status": "pending",
        "scope": "small_developer_authored_vector_retrieval_checks_not_enterprise_benchmark",
        "thresholds": {"hit_at_3_min": 0.8, "scope_violations_max": 0},
        "cases": [],
    }
    if without_product:
        report["thresholds"].update(top1_product_accuracy_min=0.8, lost_hits_at_3_max=0)
    if settings.embedding_backend == "fake" and not allow_fake:
        report["reason"] = "Real embedding required; --allow-fake only checks evaluation plumbing"
        return report
    started = time.perf_counter()
    try:
        knowledge = KnowledgeService(settings)
    except (OSError, ValueError, RuntimeError) as exc:
        report.update(reason="Index/model unavailable; see docs/embedding.md", error_type=type(exc).__name__)
        return report
    report["load_seconds"] = round(time.perf_counter() - started, 3)
    report["index_version"] = knowledge.directory.name
    report["source_hashes"] = knowledge.manifest["source_hashes"]
    report["encoder"] = {
        "model_id": knowledge.encoder.model_id,
        "revision": knowledge.encoder.revision,
        "dimension": knowledge.encoder.dimension,
        "precision": knowledge.encoder.precision,
        "cpu_threads": settings.embedding_cpu_threads,
        "encoding_config": dict(getattr(knowledge.encoder, "encoding_config", {})),
    }
    records = knowledge.vector.index.records
    known_units = {r["metadata"]["flow_id"] for r in records if r["metadata"]["status"] == "active"}
    for case in cases:
        if set(case["expected_flow_ids"]) - known_units:
            raise ValueError(f"Unknown/withdrawn evaluation label in {case['id']}")
        filters = case.get("filters", {})
        if set(filters) - {"os", "client_version", "product"}:
            raise ValueError("Invalid evaluation filter")
        provided_filters = dict(filters)
        filters = {k: v for k, v in filters.items() if not (without_product and k == "product")}
        expected_products = {
            r["metadata"]["product"] for r in records if r["metadata"]["flow_id"] in case["expected_flow_ids"]
        }
        start = time.perf_counter()
        hits = FilteredVector(knowledge.vector, filters).search(case["query"], limit=10)
        # Rank business units, so six chunks from one unit do not count as six relevant results.
        units = list(dict.fromkeys(h.record.metadata["flow_id"] for h in hits))
        rank = next((i for i, unit in enumerate(units, 1) if unit in case["expected_flow_ids"]), None)
        elapsed_ms = round((time.perf_counter() - start) * 1000, 3)
        unit_products = {}
        for hit in hits:
            unit_products.setdefault(hit.record.metadata["flow_id"], hit.record.metadata["product"])
        comparison = {}
        if without_product:
            baseline = FilteredVector(knowledge.vector, provided_filters).search(case["query"], limit=10)
            baseline_units = list(dict.fromkeys(h.record.metadata["flow_id"] for h in baseline))
            baseline_rank = next(
                (i for i, unit in enumerate(baseline_units, 1) if unit in case["expected_flow_ids"]), None
            )
            comparison = {
                "provided_filter_rank": baseline_rank,
                "rank_change": rank - baseline_rank
                if rank is not None and baseline_rank is not None
                else None,
                "lost_hit_at_3": baseline_rank is not None
                and baseline_rank <= 3
                and (rank is None or rank > 3),
            }
        report["cases"].append(
            {
                **case,
                "filters": filters,
                "provided_filters": provided_filters,
                "expected_products": sorted(expected_products),
                "ranked_flow_ids": units,
                "ranked_products": [unit_products[unit] for unit in units],
                "top1_product_match": bool(units) and unit_products[units[0]] in expected_products,
                "other_product_units_at_3": sum(
                    unit_products[unit] not in expected_products for unit in units[:3]
                ),
                **comparison,
                "first_relevant_rank": rank,
                "hit_at_1": rank == 1,
                "hit_at_3": rank is not None and rank <= 3,
                "reciprocal_rank_at_10_chunks": 1 / rank if rank else 0,
                "scope_violations": sum(not applicable(h.record.metadata, filters) for h in hits),
                "elapsed_ms": elapsed_ms,
            }
        )
    report["metrics"] = {}
    for split in ("dev", "holdout"):
        subset = [c for c in report["cases"] if c["split"] == split]
        if not subset:
            raise ValueError("Both dev and holdout cases are required")
        times = sorted(c["elapsed_ms"] for c in subset)
        report["metrics"][split] = {
            "queries": len(subset),
            "hit_at_1": sum(c["hit_at_1"] for c in subset) / len(subset),
            "hit_at_3": sum(c["hit_at_3"] for c in subset) / len(subset),
            "mrr_at_10_chunks": sum(c["reciprocal_rank_at_10_chunks"] for c in subset) / len(subset),
            "scope_violations": sum(c["scope_violations"] for c in subset),
            "top1_product_accuracy": sum(c["top1_product_match"] for c in subset) / len(subset),
            "other_product_units_at_3": sum(c["other_product_units_at_3"] for c in subset),
            "lost_hits_at_3": sum(c.get("lost_hit_at_3", False) for c in subset),
            "latency_median_ms": round(statistics.median(times), 3),
            "latency_max_ms": max(times),
        }
    report["encoding_stats"] = dict(getattr(knowledge.encoder, "stats", {}))
    report["peak_process_rss_mib"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 2)
    passed = all(m["hit_at_3"] >= 0.8 and m["scope_violations"] == 0 for m in report["metrics"].values())
    if without_product:
        passed = passed and all(
            m["top1_product_accuracy"] >= 0.8 and m["lost_hits_at_3"] == 0 for m in report["metrics"].values()
        )
    report["status"] = (
        "contract_only" if settings.embedding_backend == "fake" else "passed" if passed else "failed"
    )
    return report
