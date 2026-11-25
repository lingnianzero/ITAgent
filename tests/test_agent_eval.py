from it_helpdesk.agent_eval import DATASET, Expectation, load_cases, score
from it_helpdesk.software_followup import select_software_guide
from it_helpdesk.task_memory import TaskRecall


def test_frozen_cases_cover_memory_grounded_steps_and_recovery():
    cases = load_cases(DATASET.read_bytes())
    assert 20 <= len(cases) <= 30
    assert any(case.recover_ticket and case.turns[-1].expect.decision == "draft" for case in cases)
    assert any(turn.expect.sourced for case in cases for turn in case.turns)
    assert any(turn.expect.facts is not None for case in cases for turn in case.turns)


def test_grounding_rubric_distinguishes_step_from_safe_fallback():
    expect = Expectation(decision="procedure", sourced=True)
    snapshot = {"user_facts": {}, "context_revision": 1, "ticket_action": None}
    reply = {
        "answer_kind": "procedure",
        "answer": "查看 VPN 设置。",
        "steps": [{}],
        "evidence_ids": ["source-1"],
        "clarification_fields": [],
        "grounding": "reviewed_contextual_steps",
    }
    assert score(expect, reply, snapshot)["pass"]
    result = score(expect, {**reply, "grounding": "review_fallback_extractive"}, snapshot)
    assert result["checks"]["decision"] and not result["checks"]["grounding"] and not result["pass"]
    assert not score(expect, reply, {**snapshot, "ticket_action": {"state": "prepared"}})["pass"]


def test_software_rubric_rejects_citations_from_the_wrong_chapter():
    root = "synthetic://handbook-software-2026#"
    expect = Expectation(decision="procedure", source_prefixes=[root + "feature-access:"])
    snapshot = {"ticket_action": None}
    reply = {
        "answer_kind": "procedure",
        "answer": "核对导出权限。",
        "steps": [{}],
        "evidence_ids": ["source"],
        "clarification_fields": [],
        "evidence": [{"source": root + "windows-install:L1-L6"}],
    }
    assert not score(expect, reply, snapshot)["checks"]["applicable_source"]
    reply["evidence"][0]["source"] = root + "feature-access:L1-L6"
    assert score(expect, reply, snapshot)["pass"]


def test_windows_install_guidance_requires_an_explicit_block_and_preserves_drafting():
    recall = TaskRecall(1, {"os": ["Windows 11"]}, "办公软件提示没权限", [], [])
    assert select_software_guide("是在安装时被拦截，提示需要管理员权限。只给我一个下一步。", recall)
    assert not select_software_guide("安装不需要管理员权限。下一步怎么办？", recall)
    assert not select_software_guide("安装时提示需要管理员权限，请拟工单。下一步怎么办？", recall)
    license_case = select_software_guide("已安装，启动时提示没有可用许可证席位。下一步？", recall)
    assert license_case and license_case.flow.endswith(":license")
    access = select_software_guide("软件能打开，导出功能提示没有访问权限。下一步？", recall)
    assert access and access.flow.endswith(":feature-access")
    assert select_software_guide("安装要求管理员权限。导出功能提示没有访问权限。下一步？", recall) is None
