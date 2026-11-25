"""Handbook guidance for explicit software permission symptoms."""

import re
from dataclasses import dataclass

from it_helpdesk.llm import Answer
from it_helpdesk.runbook import Runbook
from it_helpdesk.task_memory import TaskRecall

NEXT_STEP = re.compile(r"下一步|怎么处理|怎么办|怎么安装")
OTHER_INTENT = re.compile(r"拟单|建单|工单|已经解决|只(?:是|想)?记录")


@dataclass(frozen=True)
class PermissionGuide:
    symptom: re.Pattern[str]
    flow: str
    query: str
    marker: str
    action: str
    os: str | None = None


GUIDES = (
    PermissionGuide(
        symptom=re.compile(r"安装[^。！？；]{0,25}(?<!不)(?:需要|要求)管理员权限"),
        flow="handbook-software:windows-install",
        query="Windows 11 软件安装申请与设备归属",
        marker="需要管理员权限时说明申请渠道",
        action="请通过单位的软件安装申请渠道申请安装权限，先核对并填写本次需要安装的设备。请勿提供管理员密码。",
        os="Windows 11",
    ),
    PermissionGuide(
        symptom=re.compile(r"(?:启动|激活)[^。！？；]{0,20}(?:没有|无|缺少)(?:可用)?(?:许可证|授权)席位"),
        flow="handbook-software:license",
        query="软件许可证不足 启动没有可用授权席位",
        marker="先记录软件名与脱敏提示，向软件授权渠道核对席位可用性",
        action="请记录软件名和脱敏后的报错，向单位的软件授权渠道核对是否还有可用许可证席位。",
    ),
    PermissionGuide(
        symptom=re.compile(r"(?:功能|资源)[^。！？；]{0,20}(?:没有|无|缺少)(?:使用|访问)?权限"),
        flow="handbook-software:feature-access",
        query="办公软件可正常打开 功能与资源访问权限 报表导出",
        marker="向该功能的负责人或服务台核对所需权限",
        action="请记录被拒绝的功能或资源名称、业务用途及脱敏提示，向该功能的负责人或服务台核对所需权限。",
    ),
)


def select_software_guide(question: str, recall: TaskRecall) -> PermissionGuide | None:
    if (
        "软件" not in (recall.first_question or "")
        or not NEXT_STEP.search(question)
        or OTHER_INTENT.search(question)
    ):
        return None
    matches = [guide for guide in GUIDES if guide.symptom.search(question)]
    if len(matches) != 1:
        return None
    guide = matches[0]
    return guide if guide.os is None or recall.user_facts.get("os") == [guide.os] else None


async def answer_software(tools, guide: PermissionGuide) -> dict:
    runbook = Runbook(tools)
    filters = {"product": "software"}
    if guide.os:
        filters["os"] = guide.os
    await runbook.read_flow(guide.flow, guide.query, filters)
    support = runbook.find_support(guide.flow, guide.marker)
    if support is None:
        return runbook.reply(Answer(answer="本次未能核对适用的软件权限手册，请向服务台核实下一步。"))
    return runbook.next_step(guide.flow, support, guide.action)
