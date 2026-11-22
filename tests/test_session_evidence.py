import copy
import json
from contextlib import asynccontextmanager

from langchain_core.messages import AIMessage, ToolMessage

from it_helpdesk import llm
from it_helpdesk.session_evidence import SessionEvidence


def evidence(eid, body=None, **scope):
    body = body or (eid + "原文，不得绕过权限。" * 150)
    return {
        "evidence_id": eid,
        "content": body,
        "source": "synthetic://manual",
        "source_kind": "manual",
        "is_mock": True,
        "metadata": {
            "parent_id": "manual",
            "flow_id": "flow",
            "product": "vpn",
            "os": None,
            "client_version": None,
            "status": "active",
            "text": body,
            **scope,
        },
    }


def response(ids, version="v1", **scope):
    items = [evidence(eid, **scope) for eid in ids]
    missing = [eid for eid in ["A", "B", "C"] if eid not in ids]
    return {
        "ok": True,
        "data": {
            "evidence": items,
            "context": "\n".join(e["content"] for e in items),
            "flows": [
                {
                    "flow_id": "flow",
                    "expected_evidence_ids": ["A", "B", "C"],
                    "included_evidence_ids": ids,
                    "missing_evidence_ids": missing,
                    "unavailable": {},
                    "complete": not missing,
                    "reasons": ["evidence_limit"] if missing else [],
                }
            ],
            "warnings": ["incomplete_business_flow"] if missing else [],
            "bridge": {"index_version": version, "filters": {}, "query": "问题", "backend": "test"},
        },
    }


def test_partial_overlap_sends_full_body_once_and_aggregates_coverage_without_mutating_source():
    cache = SessionEvidence()
    first, second = response(["A", "B"]), response(["B", "C"])
    original = copy.deepcopy(second)
    a = cache.deliver(first)["data"]
    b = cache.deliver(second)["data"]
    assert second == original
    assert [e["evidence_id"] for e in a["evidence"]] == ["A", "B"]
    assert [e["evidence_id"] for e in b["evidence"]] == ["C"]
    assert b["reused_evidence_ids"] == ["B"]
    assert not b["flows"][0]["complete"]  # per-call report is untouched
    assert b["session_flows"][0]["complete"]
    assert b["session_flows"][0]["covered_evidence_ids"] == ["A", "B", "C"]
    assert b["session_flows"][0]["reasons"] == []
    assert evidence("B")["content"] not in json.dumps(b, ensure_ascii=False)
    assert "text" not in b["evidence"][0]["metadata"]
    assert evidence("C")["content"] not in b["context"]
    assert cache.citation_ids == {"A", "B", "C"}
    assert cache.stats["delivered_result_chars"] < cache.stats["raw_result_chars"]


def test_all_repeated_keeps_missing_ids_and_explicit_no_new_evidence_notice():
    cache = SessionEvidence()
    cache.deliver(response(["A"]))
    result = cache.deliver(response(["A"]))["data"]
    assert result["evidence"] == []
    assert result["reused_evidence_ids"] == ["A"]
    assert "没有新增证据" in result["context"]
    assert result["session_flows"][0]["missing_evidence_ids"] == ["B", "C"]
    assert not result["session_flows"][0]["complete"]
    assert result["warnings"] == ["incomplete_business_flow"]


def test_updated_content_scope_source_and_index_are_not_silently_dropped():
    cache = SessionEvidence()
    cache.deliver(response(["A", "B"]))
    result = response(["A"])
    result["data"]["evidence"][0]["content"] = "新版正文"
    delivered = cache.deliver(result)["data"]
    assert delivered["updated_evidence_ids"] == ["A"]
    assert delivered["evidence"][0]["content"].endswith("新版正文")
    assert delivered["evidence"][0]["content_format"] == "source_span_annotated"
    changed_scope = cache.deliver(response(["A"], os="macOS"))["data"]
    assert changed_scope["updated_evidence_ids"] == ["A"]
    assert changed_scope["session_flows"][0]["covered_evidence_ids"] == ["A"]
    changed_index = cache.deliver(response(["C"], version="v2"))["data"]
    assert changed_index["delivery"]["index_changed"]
    assert not changed_index["session_flows"][0]["complete"]
    assert cache.citation_ids == {"C"}
    changed_source = response(["C"], version="v2")
    changed_source["data"]["evidence"][0]["source"] = "synthetic://other"
    assert cache.deliver(changed_source)["data"]["updated_evidence_ids"] == ["C"]


def test_unavailable_and_changed_membership_cannot_be_masked_by_history():
    cache = SessionEvidence()
    cache.deliver(response(["A", "B", "C"]))
    result = response(["A"])
    result["data"]["flows"][0]["unavailable"] = {"B": "scope_or_status_mismatch"}
    flow = cache.deliver(result)["data"]["session_flows"][0]
    assert not flow["complete"] and flow["missing_evidence_ids"] == ["B"]
    result["data"]["flows"][0]["expected_evidence_ids"].append("D")
    assert "D" in cache.deliver(result)["data"]["session_flows"][0]["missing_evidence_ids"]


def test_missing_version_reset_new_sessions_and_failed_tools_are_isolated():
    cache = SessionEvidence()
    cache.deliver(response(["A"]))
    failed = {"ok": False, "error_code": "FAILED"}
    assert cache.deliver(failed)["retrieval_assessment"]["state"] == "query_failed"
    assert cache.stats["search_calls"] == 1
    assert SessionEvidence().deliver(response(["A"]))["data"]["evidence"]
    cache.reset()  # required when message history is replaced/trimmed
    assert cache.deliver(response(["A"]))["data"]["evidence"]
    assert cache.deliver(response(["A"], version=None))["data"]["evidence"]
    assert cache.deliver(response(["A"], version=None))["data"]["evidence"]


async def test_live_ask_dispatch_deduplicates_before_tool_message_and_accepts_previous_citations(
    settings, monkeypatch
):
    requests = []

    class Model:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            requests.append(list(messages))
            step = len(requests)
            if step < 4:
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": f"call{step}",
                            "name": "search_knowledge",
                            "args": {"query": "问题"},
                        }
                    ],
                )
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "final",
                        "name": "submit_answer",
                        "args": {
                            "answer": "引用先前和新增原文。",
                            "evidence_ids": ["A", "C"],
                            "knowledge_conclusion": {"status": "evidence_available"},
                        },
                    }
                ],
            )

    @asynccontextmanager
    async def provider(_):
        yield Model()

    monkeypatch.setattr(llm, "provider", provider)

    class Tools:
        schemas = {"search_knowledge": {}}
        count = 0

        def model_tools(self):
            return []

        async def call(self, name, args):
            self.count += 1
            return response(["A", "B"] if self.count == 1 else ["B", "C"])

    result = await llm.ask(settings, Tools(), "问题", backend="live", max_calls=4)
    assert result["evidence_ids"] == ["A", "C"]
    messages = [m for m in requests[-1] if isinstance(m, ToolMessage)]
    delivered = [json.loads(m.content)["data"] for m in messages]
    assert [[e["evidence_id"] for e in d["evidence"]] for d in delivered] == [["A", "B"], ["C"], []]
    assert result["retrieval_delivery"]["repeated_evidence"] == 3
    assert result["retrieval_delivery"]["search_calls"] == 3
    assert all(
        sum(m.content.count(evidence(eid)["content"]) for m in messages) == 1 for eid in ["A", "B", "C"]
    )


def test_missing_seed_and_restrictive_filters_never_claim_complete():
    cache = SessionEvidence()
    cache.deliver(response(["A", "B", "C"], os="Windows 11"))
    filtered = response(["A"], os="Windows 11")
    filtered["data"]["bridge"]["filters"] = {"os": "macOS"}
    assert not cache.deliver(filtered)["data"]["session_flows"][0]["complete"]
    assert not cache.deliver(response([]))["data"]["session_flows"][0]["complete"]


async def test_index_switch_invalidates_stale_final_citation(settings, monkeypatch):
    count = 0
    invalid_observed = []

    class Model:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            nonlocal count
            count += 1
            if count <= 2:
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": str(count),
                            "name": "search_knowledge",
                            "args": {"query": "问题"},
                        }
                    ],
                )
            if count == 4:
                invalid_observed.append(json.loads(messages[-1].content)["error_code"])
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": str(count),
                        "name": "submit_answer",
                        "args": {
                            "answer": "资料",
                            "evidence_ids": ["A" if count == 3 else "C"],
                            "knowledge_conclusion": {"status": "evidence_available"},
                        },
                    }
                ],
            )

    @asynccontextmanager
    async def provider(_):
        yield Model()

    monkeypatch.setattr(llm, "provider", provider)

    class Tools:
        schemas = {"search_knowledge": {}}
        count = 0

        def model_tools(self):
            return []

        async def call(self, name, args):
            self.count += 1
            return response(["A"]) if self.count == 1 else response(["C"], version="v2")

    result = await llm.ask(settings, Tools(), "问题", backend="live", max_calls=4)
    assert invalid_observed == ["INVALID_ANSWER_OR_CITATION"]
    assert result["evidence_ids"] == ["C"]
