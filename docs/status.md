# 实施状态

更新：2026-11-16。当前为 v0.1 / v0.2 的可运行基础实现；两个版本均未标记完整验收。

## 已实现并离线实测

- WSL2 / Python 3.12.3 / 用户级 uv / pyproject 与 uv.lock；项目只使用 .venv；Adapt 独立源码快照、来源提交和文件摘要。
- doctor、llm-smoke、init-db、build-index、inspect-chunks、retrieve-debug、mcp-smoke、ask、ticket-create、resume、tasks、tickets。
- 官方 MCP SDK 两个实际 stdio 子进程：知识检索和业务查询/授权建单；身份由应用绑定，服务器校验归属。
- 语料搜索表示与返回正文分离：16 份 Markdown 手册由程序按标题生成搜索描述，正文扩展为完整步骤与注意事项；模板版本及独立文本哈希用于追溯。默认 Fake 不证明质量提升。
- 新增 ingestion.py：章节范围继承、Markdown 标题/段落切分、列表/表格/代码保留、相邻块与来源行定位；inspect-chunks 可按父文档查看。块规则纳入清单，旧索引要求重建。
- 业务单元分组和受控补取：从 H1/H2/H3 标题层级自动派生单元成员，不再手写源流程声明；命中子块后补取原文，按完整流程顺序装配，同步返回完整性/缺口/预算原因。跨版本/撤回成员拒绝，引用保留实际原文 ID，默认 limit 仍计入补取块。
- 独立语料库（12 份短资料＋4 份长手册、按标题解析为29个业务单元、默认42块）与独立图谱源（10 条服务目录关系），分别构建文字向量和图谱，不再复制同一批事实。支持来源追溯、两跳路径全边适用性过滤、三个输入的 hash 校验、旧索引不兼容提示及原子发布；当前项目111项测试通过，详见 verification.md，真实 embedding 效果仍未验证。
- SQLite 工单/事件/幂等账本同事务；同键不同 payload 冲突；评论和状态变更的 service 级版本控制。
- 应用动作/授权摘要先持久化；LangGraph SQLite checkpoint；真实进程终止后使用原动作恢复，返回原工单编号。
- 同任务跨进程非阻塞锁；模型请求预算、有限重试、取消传播；本地 allowlist trace。
- 实际 LangChain/OpenAI SDK 与模拟 HTTP 的请求序列化、原生工具结果回传、结构化输出契约检查。

## 待真实验证

- 未检测到 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL；llm-smoke 返回 pending，报告保存在 var/llm-capabilities.json。
- 真实 provider 工具选择、原生 JSON Schema、流式参数组装、真实单 Agent 行为：待验证，存在参数/协议返工风险。
- 真实 encoder 下载、CPU 资源与语义检索质量：未验证。Fake Encoder 不能代替检索质量验收。

## 尚待实现

- 模型 schema-3.0 检索规划器及其统一调用预算；当前明确使用确定性实体链接。
- 多轮单 Agent 状态、自主澄清/反馈闭环和受授权模型建单；当前 live ask 只读，写入通过显式 CLI。
- 协调/研究/按需审查、共享预算、上下文隔离与对照实验。
- 情景/偏好记忆、失效/删除和跨新 thread 关联任务；当前只按原任务线程恢复。
- 评论/关闭的应用授权动作与 MCP 暴露，工单字段在 CLI 中完整输入。
- 全局容量/背压、token/工具预算、完整取消边界测试、性能报告。
- Streamlit UI、独立检索与任务保留集评测、演示录屏和面试交付。

## 已知限制

这是合成单机原型，无生产身份/真实企业系统接入。版本状态依据完整指南验收，不因部分测试通过而标记版本完成。Adapt 原仓库未发现许可证文件；公开分发前需明确代码与附带旧回归数据的权利。

具体验证命令和结果见 verification.md。

当前语料输入已迁移至 data/corpus/manuals/*.md，旧 manuals.jsonl 不再使用。新增 manual_parser.py 和 business-units.json，解析器与模板版本纳入索引校验；完整流程依赖标题约定，不是自动语义证明。

项目根目录的《当前开发进度报告.md》汇总当前能力、优先级和风险；阶段状态以真实验收缺口为准。
