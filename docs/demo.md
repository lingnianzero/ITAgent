# 当前可演示范围

1. doctor 显示环境与模型配置布尔状态，不打印 key。
2. init-db、build-index、mcp-smoke 显示真实 MCP 工具发现与调用。
3. build-index 输出 corpus_count=16、chunk_count=42、graph_count=10。retrieve-debug 对比 E102 / Windows 11 / 2.0 与 1.0 的组件关系；查询“企业证书服务”查看图谱独有的依赖/影响信息。语料证据来自独立手册，Fake 排序不代表语义质量。
4. ticket-create 不带 --authorize 被拒绝；带 --authorize 后显示任务和真实持久化工单。
5. 新开 CLI 进程，resume 原 task_id，再 --replay，tickets 仍只有同一次逻辑动作的工单。
6. 切换 --user bob，无法恢复 alice 的任务或查询其工单。
7. 查看 tests/test_mcp_recovery.py 的实际进程故障注入用例与 docs/verification.md 的测试记录。

## 浏览器端 VPN 闭环

先在 `.env` 配置生成模型并运行 `uv run helpdesk build-index`，再以 `uv run helpdesk web --demo-faults` 启动，打开 `http://127.0.0.1:8765`。

1. 新建任务，点击「填入 VPN E102 示例」并发送。首轮会记录新换设备、Windows 11、客户端 2.0 和 E102。这条消息与验收脚本共用。
2. 发送「还是不行」。按实际情况选择「已登记」「未登记」或「看不到登记状态」。前两项会记录观察结果并给出刷新重连建议，第三项会请你补充设置页上的提示。
3. 点击「重连仍失败」。在默认模拟状态下，打开「决策轨迹」可依次看到用户登记、知识工具、本轮服务状态与转人工处置。打开「查看证据」可核对手册原文。点击「重连成功」的分支会确认恢复并提示验证原业务操作。
4. 发送「请拟工单」。核对草稿中的设备、报错、已尝试操作和手册证据。勾选「模拟提交后响应丢失」，点击「确认并提交」。
5. 点击「恢复结果」，再打开「查看工单详情」。核对工单编号、待处理状态和创建活动。

另开任务，发送「Windows 11，VPN 客户端 2.0，连接时错误码 E102。请查适用手册，给出处，只答是否有相关资料。」展开「决策轨迹 · 模型决定」，可查看这轮实际调用的工具和答复引用。

也可另开任务测试信息不足时的追问、重连成功后的业务复测提示，以及从 Windows 切换到 macOS 后的独立排障。真实模型的可复现验收见 [测试记录](verification.md#求职演示验收)。

### 展示 Agent 如何接续用户的简短回复

1. 发送“Windows 11 上 VPN 报错 E102，版本还没查。请先问我需要确认的信息，再继续排障。”
2. 等 Agent 询问版本后，刷新页面并重新打开同一任务，只回复 `2.0`。展开手册证据，核对操作与原文。
3. 在操作结果区登记失败，请 Agent 根据本次排查拟一张工单。核对草稿中的系统、版本、错误码、失败记录和证据。
4. 勾选模拟响应丢失并确认，刷新后点击“恢复结果”，记录工单编号。

使用 `uv run python scripts/verify-web-demo.py --scenario clarification_memory_handoff` 重放这条 Web API 链路。脚本使用真实模型和临时数据库，并检查恢复后的原工单与幂等记录。该命令会产生模型请求费用。

## 多轮排障记忆

1. 用 `helpdesk ask "VPN 连不上，Windows 11，客户端 2.0，报错 E102"` 开始，并保留输出的 `task_id`。
2. 在新进程运行 `helpdesk ask "还是不行" --task-id <任务编号> --attempted-step "刷新设备登记" --outcome failed`。
3. 运行 `helpdesk task-show <任务编号>`，核对线程编号相同、Windows 11 / 2.0 / E102 仍在，以及失败步骤来自用户登记。
4. 用同一编号提交“不是 Windows 11，是 macOS，这台 VPN 也连不上”。再次检查 `task-show`，应只看到当前设备的事实与操作。

各轮可加 `--backend live` 查看生成模型如何利用任务记忆。

## 从排障转工单

1. 用 `--backend live` 开始 VPN 排障，要求查适用手册并引用证据。
2. 沿用 `task_id`，登记“刷新设备登记” `--outcome failed`，并要求拟单。核对 `ticket_draft.payload` 中的环境、已尝试步骤和证据，并运行 `helpdesk tickets` 查看待确认阶段的业务状态。
3. 执行 `helpdesk ticket-confirm "$TASK_ID" "$DRAFT_ID"`。响应中的 `result.data.ticket_id` 是 MCP 实际返回的工单编号。
4. 演示故障恢复时，在首次确认命令追加 `--fault after-commit`。随后用新进程 `helpdesk resume "$TASK_ID"`，再查 `helpdesk tickets` 核对同一次建单只有一张工单。


长手册分块演示：`uv run helpdesk inspect-chunks --parent-id handbook-vpn-2026 --limit 20`，查看 win2-registration 的多个子块如何保留 Windows 11/2.0、共同安全限制、section_lines 和相邻块标识；再检查 mac-certificate 不继承 Windows 的步骤。

业务流程演示：inspect-chunks 中选 win2-registration / 登记与连接 的 retrieval_text，作为 retrieve-debug 输入，并提供 Windows 11、2.0、--limit 10；查看 flows.complete=true 和六个实际源块 ID。改为 --limit 2 时应出现 incomplete_business_flow、缺失块列表与中文不完整提示。Fake 精确文本仅用于展示工程机制，不证明语义召回。

完整 Markdown 输入演示：打开 data/corpus/manuals/13-handbook-vpn.md，查看 H1/H2/H3 和公共属性。源文件没有 flows。build-index 后打开当前索引的 business-units.json，对照 source_heading_line、derived_by=heading_hierarchy 和 evidence_ids，再通过 inspect-chunks 查看源文件真实行号。交接手册将原来三章组织到同一 H2 下，程序自动合并为一个业务单元，而非维护JSON成员列表。

## 同一句「还是不行」，三种处置

在配置真实生成模型和索引后，分别建立以下任务。每个任务先发送「新换的 Windows 11 电脑，VPN 客户端 2.0 报错 E102。先记录，暂时不提供步骤。」。

1. 直接发送「还是不行」。页面会请你在客户端设置中查看设备登记状态。
2. 点击「已登记」或「未登记」。页面会登记你的观察，发送「还是不行」，并给出刷新设备登记后重连的建议和手册出处。点击「看不到登记状态」则会追问设置页提示。
3. 点击「重连仍失败」。页面会登记刷新失败并发送「还是不行」。在默认模拟状态下，系统查到公司 VPN 服务正常后建议转人工。可再发送「请拟工单」，核对草稿后确认。

对照评测与复跑命令见[多轮续问实验](vpn-followup-evaluation.md)。

### 公司 VPN 整体故障

用 `DEMO_VPN_STATUS=outage uv run helpdesk web` 启动本地演示。沿用上面的 VPN E102 场景，登记「刷新设备登记」和「失败」，发送「还是不行」。系统会说明本次演示查询发现公司 VPN 整体故障、建议暂停本机排查，并在服务恢复后复测原来的业务操作。

启动时可设为 `operational` 或 `unavailable` 对照。前者建议转人工核对，后者说明公司服务状态待确认。三条续问保留原排障记录，均无需用户提供服务状态。
