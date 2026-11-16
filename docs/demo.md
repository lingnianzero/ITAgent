# 当前可演示范围

1. doctor 显示环境与模型配置布尔状态，不打印 key。
2. init-db、build-index、mcp-smoke 显示真实 MCP 工具发现与调用。
3. build-index 输出 corpus_count=16、chunk_count=42、graph_count=10。retrieve-debug 对比 E102 / Windows 11 / 2.0 与 1.0 的组件关系；查询“企业证书服务”查看图谱独有的依赖/影响信息。语料证据来自独立手册，Fake 排序不代表语义质量。
4. ticket-create 不带 --authorize 被拒绝；带 --authorize 后显示任务和真实持久化工单。
5. 新开 CLI 进程，resume 原 task_id，再 --replay，tickets 仍只有同一次逻辑动作的工单。
6. 切换 --user bob，无法恢复 alice 的任务或查询其工单。
7. 查看 tests/test_mcp_recovery.py 的实际进程故障注入用例与 docs/verification.md 的测试记录。

目前没有多轮自然语言“澄清→反馈→自主建单”的完整演示，不将显式 CLI 控制流宣传为自主 Agent 行为。真实模型未配置时演示只使用离线模式。

长手册分块演示：`uv run helpdesk inspect-chunks --parent-id handbook-vpn-2026 --limit 20`，查看 win2-registration 的多个子块如何保留 Windows 11/2.0、共同安全限制、section_lines 和相邻块标识；再检查 mac-certificate 不继承 Windows 的步骤。

业务流程演示：inspect-chunks 中选 win2-registration / 登记与连接 的 retrieval_text，作为 retrieve-debug 输入，并提供 Windows 11、2.0、--limit 10；查看 flows.complete=true 和六个实际源块 ID。改为 --limit 2 时应出现 incomplete_business_flow、缺失块列表与中文不完整提示。Fake 精确文本仅用于展示工程机制，不证明语义召回。

完整 Markdown 输入演示：打开 data/corpus/manuals/13-handbook-vpn.md，查看 H1/H2/H3 和公共属性。源文件没有 flows。build-index 后打开当前索引的 business-units.json，对照 source_heading_line、derived_by=heading_hierarchy 和 evidence_ids，再通过 inspect-chunks 查看源文件真实行号。交接手册将原来三章组织到同一 H2 下，程序自动合并为一个业务单元，而非维护JSON成员列表。
