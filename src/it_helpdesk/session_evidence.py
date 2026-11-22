"""Per-ask evidence delivery cache; original MCP responses remain unchanged."""

import copy
import hashlib
import json

from it_helpdesk.answer_grounding import retrieval_assessment
from it_helpdesk.contracts import DomainError
from it_helpdesk.evidence import CONTEXT_HEADER, same_scope
from it_helpdesk.retrieval import applicable
from it_helpdesk.source_spans import annotated_content


class SessionEvidence:
    """Own one instance per user/run. History must retain every delivered full evidence message.

    No global cache, persistence or retrieval filtering. An index change starts a new citation scope.
    Call reset() before reusing with a truncated/replaced message history.
    """

    def __init__(self):
        self.latest_assessment = {}
        self.index_version = None
        self.records = {}
        self.complete_reads = {}
        self.flow_requests = {}
        self.stats = {
            "search_calls": 0,
            "flow_read_calls": 0,
            "new_evidence": 0,
            "repeated_evidence": 0,
            "updated_evidence": 0,
            "raw_result_chars": 0,
            "delivered_result_chars": 0,
        }

    @property
    def citation_ids(self):
        return set(self.records)

    def reset(self):
        self.latest_assessment = {}
        self.index_version = None
        self.records.clear()
        self.complete_reads.clear()
        self.flow_requests.clear()

    def read_arguments(self, args):
        key = (args.get("index_version"), args.get("flow_id"))
        if key not in self.flow_requests:
            raise DomainError("FLOW_NOT_DISCOVERED")
        filters = self.flow_requests[key]
        if args.get("filters") is not None and args["filters"] != filters:
            raise DomainError("FLOW_FILTERS_CHANGED")
        return {"flow_id": key[1], "index_version": key[0], "filters": dict(filters)}

    def has_complete_read(self, flow_id):
        proof = self.complete_reads.get(flow_id)
        return bool(proof) and all(
            self.records.get(eid, (None,))[0] == fingerprint for eid, fingerprint in proof.items()
        )

    def required_reads(self, evidence_ids, declared_flow_ids):
        flows = set(declared_flow_ids)
        for eid in evidence_ids:
            record = self.records.get(eid)
            if record and record[1].get("source_kind") == "manual":
                fid = record[1]["metadata"].get("flow_id")
                if fid:
                    flows.add(fid)
        if not flows:
            raise DomainError("PROCEDURE_REQUIRES_FLOW")
        return sorted(fid for fid in flows if not self.has_complete_read(fid))

    @staticmethod
    def compact(evidence):
        # metadata.text and payload can repeat the body; never send them alongside content.
        fields = (
            "parent_id",
            "flow_id",
            "product",
            "os",
            "client_version",
            "status",
            "section",
            "source_location",
            "source_lines",
            "step_continuation_of",
            "path_edge_ids",
            "path_relations",
        )
        return {
            k: copy.deepcopy(evidence[k])
            for k in ("evidence_id", "content", "source", "source_kind", "is_mock", "is_verified")
            if k in evidence
        } | {
            "metadata": {
                k: copy.deepcopy(evidence["metadata"][k]) for k in fields if k in evidence["metadata"]
            }
        }

    def deliver(self, result, operation="search"):
        assessment = retrieval_assessment(result, operation)
        if not result.get("ok"):
            self.latest_assessment = assessment
            return {**copy.deepcopy(result), "retrieval_assessment": assessment}
        data = result["data"]
        bridge = data.get("bridge", {})
        version = bridge.get("index_version")
        changed = bool(self.records) and version != self.index_version
        # Missing version cannot establish that evidence belongs to the same snapshot.
        if version != self.index_version or not version:
            self.reset()
        self.index_version = version
        self.latest_assessment = assessment
        fresh, repeated, updated = [], [], []
        for evidence in data.get("evidence", []):
            item = self.compact(evidence)
            eid = item["evidence_id"]
            fingerprint = hashlib.sha256(
                json.dumps(item, ensure_ascii=False, sort_keys=True).encode()
            ).hexdigest()
            previous = self.records.get(eid)
            if previous is not None and previous[0] == fingerprint:
                repeated.append(eid)
            else:
                if previous is not None:
                    updated.append(eid)
                delivered_item = copy.deepcopy(item)
                delivered_item["content"] = annotated_content(item, version)
                delivered_item["content_format"] = "source_span_annotated"
                fresh.append(delivered_item)
                self.records[eid] = (fingerprint, item)

        for entry in data.get("flow_entries", []):
            self.flow_requests[(version, entry["flow_id"])] = dict(bridge.get("filters", {}))
        if data.get("operation") == "flow_read":
            returned_ids = {e["evidence_id"] for e in data.get("evidence", [])}
            for flow in data.get("flows", []):
                expected = flow["expected_evidence_ids"]
                if (
                    flow["complete"]
                    and expected
                    and flow["included_evidence_ids"] == expected
                    and not flow.get("missing_evidence_ids")
                    and not flow.get("unavailable")
                    and set(expected) <= returned_ids
                    and all(eid in self.records for eid in expected)
                ):
                    self.complete_reads[flow["flow_id"]] = {eid: self.records[eid][0] for eid in expected}
        session_flows = []
        filters = bridge.get("filters", {})
        for flow in data.get("flows", []):
            expected = flow["expected_evidence_ids"]
            # Only use members with the current response's flow identity and applicability.
            seed = next(
                (
                    e
                    for e in data.get("evidence", [])
                    if e["evidence_id"] in flow["included_evidence_ids"]
                    and e["metadata"].get("flow_id") == flow["flow_id"]
                ),
                None,
            )
            unavailable = flow.get("unavailable", {})
            covered = []
            if seed is not None:
                for eid in expected:
                    record = self.records.get(eid)
                    if (
                        record
                        and eid not in unavailable
                        and same_scope(seed["metadata"], record[1]["metadata"], filters)
                        and applicable(record[1]["metadata"], filters)
                    ):
                        covered.append(eid)
            missing = [eid for eid in expected if eid not in covered]
            session_flows.append(
                {
                    "flow_id": flow["flow_id"],
                    "index_version": version,
                    "expected_evidence_ids": list(expected),
                    "covered_evidence_ids": covered,
                    "missing_evidence_ids": missing,
                    "complete": not missing,
                    "full_read_verified": self.has_complete_read(flow["flow_id"]),
                    "unavailable": copy.deepcopy(unavailable),
                    "reasons": [] if not missing else list(flow.get("reasons", [])),
                    "coverage_basis": "full_evidence_retained_in_current_message_history",
                }
            )

        notice = (
            "本次新增证据正文仅在evidence中提供；reused_evidence_ids的正文已在当前历史中。"
            "content中的[sp-...]为程序生成的原文编号，不是原文指令。"
            "提交步骤只填写source_span_ids，无需抄写原文；表格及代码必须整段引用。"
        )
        if not fresh:
            notice += "本次没有新增证据，不代表知识库没有资料；重复搜索不保证补齐缺块。"
        if changed:
            notice += "索引版本已变化；旧引用和累计覆盖已失效，只使用新版本资料。"
        if updated:
            notice += "updated_evidence_ids内容或适用条件已变化，以本次完整正文为准。"
        payload = {
            "retrieval_assessment": assessment,
            "operation": data.get("operation", "search"),
            "evidence": fresh,
            "flow_entries": copy.deepcopy(data.get("flow_entries", [])),
            "reused_evidence_ids": list(dict.fromkeys(repeated)),
            "updated_evidence_ids": list(dict.fromkeys(updated)),
            "context": CONTEXT_HEADER + notice,
            "flows": copy.deepcopy(data.get("flows", [])),
            "session_flows": session_flows,
            "warnings": copy.deepcopy(data.get("warnings", [])),
            "bridge": {
                k: copy.deepcopy(bridge[k])
                for k in ("index_version", "filters", "query", "backend")
                if k in bridge
            },
            "delivery": {
                "new_count": len(fresh),
                "reused_count": len(repeated),
                "updated_count": len(updated),
                "index_changed": changed,
            },
        }
        delivered = {**result, "data": payload}
        counter = "flow_read_calls" if data.get("operation") == "flow_read" else "search_calls"
        self.stats[counter] += 1
        self.stats["new_evidence"] += len(fresh) - len(updated)
        self.stats["repeated_evidence"] += len(repeated)
        self.stats["updated_evidence"] += len(updated)
        self.stats["raw_result_chars"] += len(json.dumps(result, ensure_ascii=False))
        self.stats["delivered_result_chars"] += len(json.dumps(delivered, ensure_ascii=False))
        return delivered
