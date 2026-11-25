"""A401 follow-ups based on user-confirmed recovery progress and current handbook evidence."""

import re
from enum import StrEnum

from it_helpdesk.llm import Answer, evidence_preview
from it_helpdesk.runbook import UNRESOLVED, Runbook
from it_helpdesk.task_memory import AttemptOutcome, TaskRecall

FLOW = "handbook-account:locked"
ESCALATION_FLOW = "account-lock:section"
TRUSTED_ENTRY = "已确认公司门户的自助恢复入口"
RECOVERY = "尝试自助恢复"


class AccountRoute(StrEnum):
    clarify = "clarification"
    recover = "procedure"
    escalate = "escalation"


def route_account(question: str, recall: TaskRecall) -> AccountRoute | None:
    if recall.user_facts.get("error_code") != ["A401"] or not UNRESOLVED.fullmatch(
        question.strip().rstrip("。.!！")
    ):
        return None
    entry = None
    for attempt in reversed(recall.current_issue_attempts):
        step = attempt["step"].strip().rstrip("。.")
        outcome = attempt["outcome"]
        if re.fullmatch(r"(?:尝试|使用)?自助恢复(?:账号)?", step):
            return AccountRoute.escalate if outcome == AttemptOutcome.failed else AccountRoute.clarify
        if step == TRUSTED_ENTRY and entry is None:
            entry = outcome
    return AccountRoute.recover if entry == AttemptOutcome.succeeded else AccountRoute.clarify


async def answer_account(tools, route: AccountRoute) -> dict:
    runbook = Runbook(tools)
    if route == AccountRoute.clarify:
        return runbook.reply(
            Answer(
                answer=(
                    "你是从哪个应用和登录入口遇到 A401 的？请提供脱敏后的报错原文，"
                    "并确认是否能从公司门户找到自助恢复入口。请勿在聊天里提供密码或验证码。"
                ),
                answer_kind="clarification",
                response_scope="clarification",
            )
        ) | {"feedback_steps": [TRUSTED_ENTRY]}

    if route == AccountRoute.escalate:
        flow, marker = ESCALATION_FLOW, "若没有可用入口或问题持续"
    else:
        flow, marker = FLOW, "建议使用已确认的模拟自助恢复入口"
    await runbook.read_flow(flow, "账号锁定与密码错误 A401 自助恢复", {"product": "account"})
    support = runbook.find_support(flow, marker)
    if support is None:
        return runbook.reply(Answer(answer="本次未能核对账号恢复手册，已保留你登记的排查结果。"))
    item, _ = support
    eid = item["evidence_id"]
    evidence = [evidence_preview(item)]
    if route == AccountRoute.escalate:
        return runbook.reply(
            Answer(
                answer="已记录自助恢复失败。按账号锁定手册，建议转人工核对登录入口和报错。你可以回复「请拟工单」查看草稿。",
                evidence_ids=[eid],
            ),
            evidence=evidence,
            disposition="escalation",
        )
    action = (
        "请从你确认的公司门户自助恢复入口按页面指引操作，再尝试原来的登录。请勿在聊天里提供密码或验证码。"
    )
    return runbook.next_step(FLOW, support, action) | {"feedback_steps": [RECOVERY]}
