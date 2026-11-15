# 当前可演示范围

1. doctor 显示环境与模型配置布尔状态，不打印 key。
2. seed-demo、build-index、mcp-smoke 显示真实 MCP 工具发现与调用。
3. retrieve-debug 对比 E102 / Windows 11 / 2.0 与 1.0 的证据条件。
4. ticket-create 不带 --authorize 被拒绝；带 --authorize 后显示任务和真实持久化工单。
5. 新开 CLI 进程，resume 原 task_id，再 --replay，tickets 仍只有同一次逻辑动作的工单。
6. 切换 --user bob，无法恢复 alice 的任务或查询其工单。
7. 查看 tests/test_mcp_recovery.py 的实际进程故障注入用例与 docs/verification.md 的测试记录。

目前没有多轮自然语言“澄清→反馈→自主建单”的完整演示，不将显式 CLI 控制流宣传为自主 Agent 行为。真实模型未配置时演示只使用离线模式。
