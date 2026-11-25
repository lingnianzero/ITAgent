"""Source-backed routing for unresolved Windows VPN registration follow-ups."""

import re
from enum import StrEnum

from mcp.shared.exceptions import McpError

from it_helpdesk.llm import Answer, evidence_preview
from it_helpdesk.runbook import UNRESOLVED, Runbook
from it_helpdesk.task_memory import AttemptOutcome, TaskRecall

FLOW = "handbook-vpn:win2-registration"
DEMO_QUESTION = "新换的 Windows 11 电脑，VPN 客户端 2.0 报错 E102。先记录，暂时不提供步骤。"
REGISTRATION_CHECK = "查看设备登记状态"
RECONNECT = "刷新设备登记"
RECOVERED = "刷新设备登记后，VPN 已恢复连接。"
INCIDENT_FLOW = "handbook-vpn:incident"
FILTERS = {"os": "Windows 11", "client_version": "2.0", "product": "vpn"}
NEW_DEVICE = re.compile(r"新电脑|新换|换(?:了|过)?电脑|换机|新设备", re.I)
CHECK = re.compile(r"(?:查看|检查|确认)(?:设备)?登记状态")
REFRESH = re.compile(r"刷新(?:设备)?登记(?:后(?:重新连接|重连)(?: ?vpn)?)?")


class Route(StrEnum):
    clarify = "clarification"
    proceed = "procedure"
    check_service = "check_service"
    resolved = "resolved"


def route_followup(question: str, recall: TaskRecall) -> Route | None:
    initial = recall.first_question or ""
    if (
        "vpn" not in initial.casefold()
        or not NEW_DEVICE.search(initial)
        or recall.user_facts.get("os") != ["Windows 11"]
        or recall.user_facts.get("client_version") != ["2.0"]
        or recall.user_facts.get("error_code") != ["E102"]
    ):
        return None
    if question == RECOVERED and recall.current_issue_attempts:
        latest = recall.current_issue_attempts[-1]
        if latest["step"] == RECONNECT and latest["outcome"] == AttemptOutcome.succeeded:
            return Route.resolved
    if not UNRESOLVED.fullmatch(question.strip().rstrip("。.!！")):
        return None
    check = refresh = None
    for attempt in recall.current_issue_attempts:
        step = attempt["step"].strip().casefold().rstrip("。.")
        if CHECK.fullmatch(step):
            check = attempt["outcome"]
        if REFRESH.fullmatch(step):
            refresh = attempt["outcome"]
    if refresh == AttemptOutcome.failed:
        return Route.check_service
    if refresh is None and check == AttemptOutcome.succeeded:
        return Route.proceed
    return Route.clarify


async def answer_followup(tools, route: Route) -> dict:
    runbook = Runbook(tools)
    session = runbook.session
    if route == Route.resolved:
        return runbook.reply(
            Answer(answer="已记录 VPN 恢复连接。请验证刚才受影响的业务操作是否也已恢复。"),
            disposition="resolved",
        )
    if route == Route.clarify:
        return runbook.reply(
            Answer(
                answer="请在 VPN 客户端设置里查看设备登记状态，并选择实际看到的结果。"
                "若看不到，请补充设置页上的脱敏提示。",
                answer_kind="clarification",
                response_scope="clarification",
                clarification_fields=["attempted_step"],
            )
        ) | {"feedback_kind": "vpn_registration"}

    await runbook.read_flow(FLOW, "Windows 11 VPN 2.0 E102 新设备登记 刷新设备登记 整理升级清单", FILTERS)

    support = (
        runbook.find_support(FLOW, "使用客户端已有的刷新设备登记功能") if route == Route.proceed else None
    )
    if not session.has_complete_read(FLOW) or (route == Route.proceed and support is None):
        return runbook.reply(Answer(answer="这次未能核对适用的 VPN 手册。已保留你的排障结果，请稍后重试。"))
    if support is not None:
        action = "请在 VPN 客户端设置里刷新设备登记，再重新连接一次 VPN。"
        return runbook.next_step(FLOW, support, action) | {
            "feedback_kind": "vpn_reconnect",
            "feedback_steps": [RECONNECT],
        }
    try:
        status = await runbook.call("get_service_status", {"service_name": "vpn"})
    except (TimeoutError, McpError):
        status = {"ok": False, "error_code": "SERVICE_STATUS_UNAVAILABLE"}
        runbook.trace.append({"tool": "get_service_status", "error_code": status["error_code"]})

    data = status.get("data")
    state = (
        data.get("status")
        if status["ok"] and isinstance(data, dict) and data.get("service") == "vpn"
        else None
    )
    observation = {"service": "vpn", "status": "unknown", "error_code": status.get("error_code")}
    branch = runbook.find_support(FLOW, "E102 持续且服务正常")
    evidence = [evidence_preview(branch[0])] if branch else []
    disposition = "service_status_unknown"
    answer = "已保留刷新设备登记失败的记录。本次未能确认公司 VPN 服务状态，请先核对服务告警，再决定下一步。"
    if state in ("operational", "outage"):
        mock = data.get("is_mock", False)
        observation = {"service": "vpn", "status": state, "is_mock": mock}
        observed = "本次演示状态查询" if mock else "本次服务状态查询"
        if state == "operational":
            answer = f"已记录刷新设备登记后仍失败，{observed}显示公司 VPN 服务正常。"
            if branch:
                disposition = "escalation"
                answer += "按手册建议转人工核对。你可以回复「请拟工单」查看草稿。"
            else:
                disposition = "answer"
                answer += "这次未能核对手册中的下一步。"
        else:
            disposition = "service_outage"
            answer = f"已记录刷新设备登记后仍无法连接。{observed}显示公司 VPN 服务存在整体故障。"
            outage = runbook.find_support(FLOW, "服务查询提示整体故障")
            evidence = [evidence_preview(outage[0])] if outage else []
            if outage:
                answer += "请先暂停本机排查，避免重复刷新。"
            await runbook.read_flow(
                INCIDENT_FLOW, "VPN 整体事件与个人问题的区分 服务故障 恢复后核对", FILTERS
            )
            incident = runbook.find_support(INCIDENT_FLOW, "状态恢复后请用户验证原来的业务操作")
            # Recheck the registration proof too if the second search changed snapshots.
            if not session.has_complete_read(FLOW):
                evidence.clear()
            if incident:
                evidence.append(evidence_preview(incident[0]))
                answer += "服务恢复后再试原来的业务操作。如果仍连不上，可以沿用这次的排查记录继续核对。"
    return runbook.reply(
        Answer(answer=answer, evidence_ids=[item["evidence_id"] for item in evidence]),
        evidence=evidence,
        disposition=disposition,
    ) | {"service_observation": observation}
