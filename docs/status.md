# 实施状态

更新：2026-11-23。当前是合成单机研发原型，尚未完整版本验收。权威汇总见[当前开发进度报告](../当前开发进度报告.md)和[本轮新增报告](新增进度报告-2026-11-23.md)。

## 已实现

- CLI与真实stdio知识/业务MCP；SQLite授权意图、业务幂等事务、LangGraph checkpoint及独立进程恢复。
- 16份Markdown、29个业务单元、真实BGE-small CPU 52块，完整正文编码、token超限细分、源位置追溯；10条独立图谱关系。
- search_knowledge只发现命中片段；get_business_flow按索引快照完整读取单元，独立大小保护，范围/状态/成员校验。
- 生成Agent＋按需只读Reviewer，同模型、独立上下文、共享预算、一次修订及失败原文兜底；未实现独立Researcher/Coordinator任务图。
- 会话证据去重、原文span编号、事实catalog编号，程序处理来源、引用、完整读取、未知/冲突与无效工具调用协议。
- Reviewer逐项supported/conflict/uncertain，程序推导证据父级和结论；保留完整业务单元输入。
- 官方DeepSeek请求max_tokens适配及独立Reviewer none/4096配置，其他provider保持原契约。
- 检索、审查短中长可靠性、推理强度、冻结重放与全链路耗时的正式报告。付费测试仅显式运行。

## 当前证据

- 固定12题检索Top-3：开发6/6、固定保留6/6，去产品条件仍保持；仅小样本、不代表真实企业效果。
- Reviewer前后各24次：可用13→20，长组2/8→7/8；unknown精确clarify仍0/6。数据修正及全部失败保留。
- 2026-11-23全链条10次请求、45.774秒，程序两次拦截、Reviewer修订后批准，最终不将E102当设备；不保证其他输入正确。
- 最新完整离线/本地模型回归244项通过，Adapt80通过/1跳过；发布前复验见verification.md。

## 尚未验收

真实回答语义可靠性、审查未知/冲突分类、坏JSON与截断恢复成本；任意自然语言事实抽取；生产认证/企业系统；
持久多轮排障和问答到授权写入；多类别完整建单；长期记忆；UI；大规模索引、负载、背压和完整token控制。
原生JSON Schema兼容性失败记录仍有效，不把工具calling可用等同所有输出协议可用。

## 资料索引

- [检索状态追踪](retrieval-progress.md)、[搜索与读取解耦](business-flow-read.md)
- [Reviewer实现](reviewer.md)、[最新可靠性对照](reviewer-reliability.md)
- [程序事实引用](fact-references.md)、[最新全链路时序](full-chain-2026-11-23.md)
- [测试记录](verification.md)

历史报告描述当时契约和配置，当前在线行为以源码及本页汇总为准。原始运行记录与密钥不纳入版本管理。
