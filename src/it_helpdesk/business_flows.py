"""Deterministic, all-or-error reading of one declared business unit."""

import copy
import json

from it_helpdesk.contracts import DomainError
from it_helpdesk.evidence import CONTEXT_HEADER, flow_notice, render_block, same_scope


def validate_filters(filters):
    if filters is None:
        return {}
    if not isinstance(filters, dict) or set(filters) - {"os", "client_version", "product"}:
        raise ValueError("Invalid filters")
    if any(v is not None and not isinstance(v, str) for v in filters.values()):
        raise ValueError("Filter values must be strings")
    return dict(filters)


class BusinessFlowReader:
    def __init__(self, records, units, index_version, max_response_chars):
        self.records = {r["id"]: r for r in records}
        self.units = {u["flow_id"]: u for u in units}
        self.index_version = index_version
        self.max_response_chars = max_response_chars

    def entry(self, flow_id):
        unit = self.units.get(flow_id)
        if unit is None:
            raise DomainError("FLOW_NOT_FOUND")
        ids = unit["evidence_ids"]
        return {
            "flow_id": flow_id,
            "index_version": self.index_version,
            "title": unit["title"],
            "scope": copy.deepcopy(unit["scope"]),
            "member_count": len(ids),
            "content_chars": sum(len(self.records[eid]["content"]) for eid in ids if eid in self.records),
            "max_response_chars": self.max_response_chars,
            "read_tool": "get_business_flow",
            "notice": "搜索片段不是完整流程。需要完整操作时按此版本和flow_id读取。",
        }

    def read(self, flow_id, index_version, filters=None):
        filters = validate_filters(filters)
        if index_version != self.index_version:
            raise DomainError("INDEX_VERSION_MISMATCH")
        unit = self.units.get(flow_id)
        if unit is None:
            raise DomainError("FLOW_NOT_FOUND")
        expected = unit["evidence_ids"]
        if not expected or len(expected) != len(set(expected)):
            raise DomainError("FLOW_MEMBERSHIP_INVALID")
        records = [self.records.get(eid) for eid in expected]
        if any(r is None for r in records):
            raise DomainError("FLOW_INCOMPLETE")
        seed = records[0]["metadata"]
        if any(seed.get(k) != unit["scope"].get(k) for k in ("product", "os", "client_version", "status")):
            raise DomainError("FLOW_MEMBERSHIP_INVALID")
        for record in records:
            meta = record["metadata"]
            if meta.get("status") != "active" or not same_scope(seed, meta, filters):
                raise DomainError("FLOW_SCOPE_OR_STATUS_MISMATCH")
            if (
                meta.get("flow_id") != flow_id
                or meta.get("parent_id") != unit["parent_id"]
                or meta.get("flow_evidence_ids") != expected
                or meta.get("section_id") not in unit["section_ids"]
            ):
                raise DomainError("FLOW_MEMBERSHIP_INVALID")
        evidence = [
            {
                "evidence_id": r["id"],
                "source_kind": r["source_kind"],
                "content": r["content"],
                "source": r["source"],
                "rank": i,
                "score": None,
                "is_mock": r["is_mock"],
                "is_verified": r.get("is_verified"),
                "metadata": {
                    **copy.deepcopy(r["metadata"]),
                    "retrieval_route": "flow_read",
                    "retrieval_method": "flow_read",
                    "flow_status": "complete",
                },
            }
            for i, r in enumerate(records, 1)
        ]
        report = {
            "flow_id": flow_id,
            "trigger_evidence_id": expected[0],
            "expected_evidence_ids": list(expected),
            "included_evidence_ids": list(expected),
            "missing_evidence_ids": [],
            "unavailable": {},
            "complete": True,
            "reasons": [],
        }
        result = {
            "operation": "flow_read",
            "status": "complete",
            "evidence": evidence,
            "flows": [report],
            "flow_entries": [self.entry(flow_id)],
            "warnings": [],
            "context": CONTEXT_HEADER + flow_notice(report) + "".join(render_block(e) for e in evidence),
            "bridge": {"index_version": self.index_version, "filters": filters},
        }
        # Bound the entire serialized result, including metadata and duplicated display context.
        if len(json.dumps(result, ensure_ascii=False)) > self.max_response_chars:
            raise DomainError("FLOW_TOO_LARGE")
        return result


def assemble_search_hits(candidates, reader, *, limit, max_chars):
    """Keep actual hits only; enumerate flow entry points without fetching siblings."""
    selected, seen, warnings = [], set(), []
    context = CONTEXT_HEADER + "搜索命中片段不等于完整操作流程；需要完整流程时调用get_business_flow。\n"
    for candidate in candidates:
        eid = candidate["evidence_id"]
        if eid in seen:
            continue
        if len(selected) >= limit:
            warnings.append("search_evidence_limit")
            break
        block = render_block(candidate)
        if len(context) + len(block) > max_chars:
            warnings.append("context_budget_exhausted")
            continue
        selected.append(copy.deepcopy(candidate))
        seen.add(eid)
        context += block
    flows, entries = [], []
    for flow_id in dict.fromkeys(
        e["metadata"].get("flow_id") for e in selected if e["source_kind"] == "manual"
    ):
        if not flow_id:
            continue
        entry = reader.entry(flow_id)
        expected = reader.units[flow_id]["evidence_ids"]
        included = [eid for eid in expected if eid in seen]
        missing = [eid for eid in expected if eid not in seen]
        flows.append(
            {
                "flow_id": flow_id,
                "trigger_evidence_id": included[0],
                "expected_evidence_ids": list(expected),
                "included_evidence_ids": included,
                "missing_evidence_ids": missing,
                "unavailable": {},
                "complete": not missing,
                "reasons": ["search_hits_only"] if missing else [],
            }
        )
        entries.append(entry)
    for rank, e in enumerate(selected, 1):
        e["rank"] = rank
    return selected, context, flows, entries, warnings
