# 技术决策与接口核对

核对日期：2026-11-15。以 uv.lock 和实际测试为准。

## 依赖与官方资料

- Python 3.12.3，兼容 Adapt 的 >=3.11,<3.13；无需额外安装 3.11。
- uv 0.13.8、uvx 与 GitHub CLI 安装于用户级 ~/.local/bin；项目只保留 .venv，不修改系统 Python。锁文件保留解析后的全部版本。早期临时 .bootstrap 已迁移清理，GitHub 凭据助手同步更新为用户级 gh 路径。
- LangGraph 1.2.22 + langgraph-checkpoint-sqlite 3.1.3：使用 StateGraph、AsyncSqliteSaver、thread_id、ainvoke(None) 和 durability="sync"；真实重启测试验证。
- langchain-openai 1.8.0 / OpenAI SDK 3.51.0：ChatOpenAI 原生 bind_tools 与 JSON Schema；SDK 模拟 HTTP 测试和真实兼容性测试分别记录。
- 官方 MCP SDK 1.30.0 的内置 FastMCP；没有安装独立 fastmcp 包。官方 v1.x 文档已声明它是维护线、v2 为当前稳定线。本阶段明确锁定经跨进程验证的 v1 API，不宣称它是最新主版本；升级 v2 需单独迁移与回归。
- Pydantic v2、SQLite WAL / 5 秒 busy timeout、Ruff、pytest。只读 MCP 与写执行层分离。

官方核对入口：

- https://docs.langchain.com/oss/python/langgraph/persistence
- https://docs.langchain.com/oss/python/langgraph/interrupts
- https://docs.langchain.com/oss/python/integrations/chat/openai
- https://github.com/modelcontextprotocol/python-sdk/tree/v1.x

检查了官方页面并核对已安装 SDK 签名；这些记录不替代 provider 的真实验证。

## Adapt 快照

复用源提交与文件摘要记录在 adapt-source.json。采用源工作区快照，包含其中已有未提交源码变更；原仓库保持不变。仅复制运行源码、领域配置、测试、示例及回归所需旧数据，不包含 .env、Windows 环境、缓存或旧索引。新增 IT 逻辑均在 src/it_helpdesk，不修改 vendor 算法。

源仓库未发现许可证文件。保留 README 与归属记录，公开分发前需确认用户对源代码及数据的分发权利。

## 数据与事务边界

application.sqlite 保存用户归属、任务、线程与不可变动作、授权摘要；business.sqlite 保存工单、事件及幂等结果账本；checkpoints.sqlite 保存图执行状态。工单与账本在同一 SQLite 事务提交，应用库和 checkpoint 不与该事务组成分布式事务。

prepare_ticket 必须获得明确授权；授权摘要绑定最终规范化 payload。同任务 create_ticket 槽复用原 operation_id 与 key，payload 改变返回冲突。MCP 写工具只接受 operation_id，在服务端读取归属和授权，模型无法通过任意 user_id 或 payload 绕过。

未知结果通过原操作重试核对账本。准确表述为“允许重复派发，通过业务幂等避免重复建单”，不宣称框架提供端到端 exactly-once。

本地 stdio 进程的 --user 由应用注入并校验在 demo 用户集合内。隔离针对应用调用者，不能抵御可直接改本地 SQLite 文件的操作系统用户，不是生产认证。

## 暂缓的功能

先固定受控单机执行基础；不引入 Redis、队列服务或服务端部署。真实模型兼容性未验证；真实 embedding 资源未验证。多 Agent、长期记忆和 UI 在执行基础上增量实现。生产身份、真实权限审批、密码重置与真实系统操作不属于本原型。

## 检索来源调整（2026-11-16）

按用户明确需求，将语料与图谱改为不同来源、互补内容。手册只用于文字向量，独立服务目录关系只用于图谱；共同领域不意味着事实必须相同。原实施指南中的“同一事实源生成两路”要求同步修订。图谱仍为合成静态关系，不宣称实时服务状态或真实企业拓扑。当前不新增跨路 fact_id 合并算法，因为这次目标是独立来源覆盖，而非重复事实融合。

## 检索文本与返回正文分离（2026-11-16）

每条语料单独维护 search.summary/questions/keywords 和完整 text。retrieval_text 由标题、适用条件和搜索描述组织，content 保留完整操作章节、条件与安全限制；不在线生成摘要，也不把搜索描述当作事实来源。模板标识 manual-search-content-v2 纳入外层和向量清单，旧索引需重建。相同 fact_id/source_id 保留，图谱输入不变。编码时使用 retrieval_text、命中返回 content，已通过实际 Adapt 构建/加载测试确认；真实检索效果仍需评测。

## 多章节长语料与可追溯分块（2026-11-16）

采用结构化章节元数据配合确定性 Markdown 切分，避免通过模型猜测系统、版本和安全限制。新增 ingestion.py，Pydantic 校验两种互斥输入；短 FAQ 保留原 ID，多章节手册用独立章节描述与局部原文编码。默认按 1000 字符软目标、6000 字符原子上限，连续步骤/表格/围栏不硬切；共享条件和父标题说明重复到对应块，超大上下文明确报错。

不引入新的 tokenizer 或解析重依赖，不把字符阈值宣称为 token 上限。当前不实现自动 parent-child 补取，仅提供关联 ID、来源行和 inspect-chunks；先验证没有丢条件、串版本、拆坏表格或把全文复制回每块，再用真实编码器评估质量。

新清单区分输入文档数/知识块数，记录完整切分参数与规则版本；旧索引需重建。最终上下文在恢复图谱元数据后再次按完整块预算，并同步诊断计数。图谱来源保持独立，未修改 Adapt 核心算法或工单数据库。

## 按业务单元补齐上下文（2026-11-16）

新增 BusinessFlow 显式有序章节成员声明，未声明章节默认自成组；同一单元不允许混用系统/版本。索引保留完整 flow_evidence_ids 清单，补取和完整性判断不依赖 Top-K 是否碰巧召回全部步骤。template 升为 manual-search-content-v4。

召回后从当前索引取回原文，按源块 ID 引用，补取分数为 null 而不是复制相似度；完整块预算含 limit、单流程字符/数量和全局字符数。资料撤回/丢失/条件不符都保留缺失原因。保留部分合法证据，但显式提示不能当作完整方案；complete 仅表达声明成员的获取覆盖，不是业务事实证明。此方案不增加模型调用，不修改 Adapt 核心或业务写权限。

## 从完整 Markdown 自动派生业务单元

按用户最新约定，H2 完整排障单元的所有后代形成一个流程，H1 前言/公共限制继承。源语料只保留完整手册，无人工 sections/flows/search；可选锚点仅保持ID。解析器生成业务单元、成员清单和结构搜索表示，business-units.json 可检查派生依据。parser_version 与 manual-search-content-v5 强制旧索引重建。系统和版本用正文可读属性精确解释，不从语义猜测；并未新增 LLM 流程提取。
