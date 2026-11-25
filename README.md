# 企业 IT 服务台 Agent

基于合成企业资料的本地 IT 服务台 Agent。Web 和 CLI 均可开启任务、接续排障、核对手册证据和确认工单。真实 LLM 根据任务记忆拟单，用户确认后经 stdio MCP 写入 SQLite，使用幂等账本与 LangGraph 恢复提交结果。

**约 1 分钟浏览器演示**。从 VPN 排障反馈开始，展开工具与决策轨迹，确认工单，再从提交响应丢失中找回同一工单。[观看录屏](docs/assets/vpn-demo.mp4) · [逐步演示](docs/demo.md#浏览器端-vpn-闭环)

## 项目能力

- **多轮排障与任务记忆**。覆盖 VPN、企业账号和办公软件权限。任务保留设备环境、用户反馈及尝试结果，重启后可接续排障。
- **工具调用与决策轨迹**。Agent 通过独立的知识和业务 MCP 查询手册与服务状态。页面展示模型选择或手册规则分流、实际工具调用与证据引用。
- **多用户与工单恢复**。管理员可新增、启用和停用账号。成员各自查看任务和工单。应用在用户确认后写入工单，提交响应丢失时可恢复原结果。 [架构说明](docs/architecture.md)

| 验证 | 结果 | 范围 |
|---|---:|---|
| Web 全链路验收 | 11/11 场景 | 真实生成模型、本地 BGE 和 stdio MCP，共 44 轮。 [验收记录](docs/verification.md#求职演示验收) |
| 工具调用 Agent 正确处置 | 36/42 轮 | 冻结的 21 个 VPN、账号、软件任务。 [三组对照](docs/agent-decision-evaluation.md) |
| VPN 服务状态分支 | 3/3 | 模拟服务正常、整体故障、状态查询不可用。 [状态对照](docs/vpn-followup-evaluation.md#本轮服务状态对照) |
| 工单响应丢失恢复 | 同一工单 | 用户确认后真实写入 SQLite，恢复不重复创建。 [验证记录](docs/verification.md) |

## 本地启动

需要 Python 3.11 或 3.12 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。在 Linux 或 WSL2 的项目目录运行：

```bash
uv sync --locked --group dev
uv run helpdesk build-index
uv run helpdesk web --demo-faults
```

打开 `http://127.0.0.1:8765`。不配置模型也可查看离线检索证据。演示多轮 Agent 与拟单需在本地 `.env` 设置模型连接，配置项见 [.env.example](.env.example)。默认 Fake Encoder 用于快速体验；配置本地 BGE 后可体验真实语义检索，切换编码器后重建索引。 [BGE 接入](docs/embedding.md)

## 浏览器演示

Web 与 CLI 复用任务和工单逻辑。Web 仅绑定本机，空白账号库默认使用演示身份 `alice`。设置 `DEMO_ADMIN_PASSWORD` 可启用管理员登录并新增、停用账号。配置旧演示密码也可继续使用 Alice 和 Bob。详见 [账号管理](docs/account-management.md)。

使用 `uv run helpdesk web --demo-faults` 可在确认工单前选择模拟提交后响应丢失。刷新后点击“恢复结果”可取回原工单。完整操作见 [演示步骤](docs/demo.md#浏览器端-vpn-闭环)。

```bash
uv run python scripts/verify-web-demo.py --scenario vpn_followup_decisions
```

这条命令使用 `.env` 配置的付费生成模型复跑录屏主线，在临时索引和数据库中检查决策轨迹、工单确认与恢复。省略 `--scenario` 可跑全部 Web 验收场景，报告默认写入 `var/web-demo-verification.json`。常规回归使用 `bash scripts/verify.sh`。

账号锁定 A401 也可演示从澄清、核对手册和自助恢复，到转人工及授权建单。双用户操作方法和实验见 [A401 与双用户验收](docs/account-followup-evaluation.md)。

办公软件权限演示先区分安装、许可证与具体功能访问，再用适用手册给出下一步。许可证场景可继续拟单并验证提交恢复。见 [软件权限评测](docs/software-permissions-evaluation.md)。

## 任务级记忆

首次 `ask` 返回 `task_id`；用同一编号在新进程继续排障。以下示例可离线执行，配置生成模型后可在每轮加 `--backend live`。

```bash
uv run helpdesk ask "VPN 连不上，Windows 11，客户端 2.0，报错 E102"
uv run helpdesk ask "还是不行" --task-id <任务编号> --attempted-step "刷新设备登记" --outcome failed
uv run helpdesk task-show <任务编号>
uv run helpdesk ask "不是 Windows 11，是 macOS，这台 VPN 也连不上" --task-id <任务编号>
```

`task-show` 展示当前设备范围、事实、近期答复、证据编号和已登记的用户操作。`--attempted-step` 记录实际做过的操作，自然语言反馈也随原话保存在对话中。显式设备切换会开启新上下文，也可手动使用 `--reset-context`。历史证据需在本轮重新检索才可引用。任务数据库保存在本地，只用合成资料演示。

实时模式下，若上一轮明确询问客户端版本或错误码，用户只回复 `2.0` 或 `E102` 也可写入当前任务的事实账本。可以用 `task-show` 检查记录，重启进程后继续同一任务。

用同一句「还是不行」可以演示三种处置。新换的 Windows 11 设备上，VPN 客户端 2.0 报 E102 时，Agent 会根据已登记的操作结果追问、查证据后给下一步，或在本轮演示服务查询支持时建议转人工。参见 [续问演示与评测](docs/vpn-followup-evaluation.md)。

## 从问答建单

在 `--backend live` 的同一任务中，告诉助手排障结果并要求拟单。以下命令使用上一节首轮返回的任务编号。

```bash
uv run helpdesk ask "刷新后还是失败，请拟一张转人工工单" --backend live \
  --task-id "$TASK_ID" --attempted-step "刷新设备登记" --outcome failed
uv run helpdesk task-show "$TASK_ID"
# 核对 ticket_draft.payload 后，将该草稿的 draft_id 赋给 DRAFT_ID
uv run helpdesk ticket-confirm "$TASK_ID" "$DRAFT_ID"
```

`ask` 返回草稿。模型提出标题和分类，应用从用户原话、实际登记的操作结果和检索证据编号组装工单。`ticket-confirm` 是对指定草稿的授权，会派发原有业务 MCP 并在成功时返回工单编号。新一轮问答会让旧的待确认草稿失效，需要重新拟单。若确认后没有收到结果，执行 `helpdesk resume "$TASK_ID"`，或重复确认同一份草稿，都会复用原操作。

## 手动建单与恢复

```bash
uv run helpdesk ticket-create "VPN E102" "Windows 11 / 客户端 2.0，刷新设备登记仍失败" --authorize
uv run helpdesk tasks
uv run helpdesk tickets
uv run helpdesk resume <输出的task_id>
uv run helpdesk resume <同一task_id> --replay
```

`--authorize` 表示对本次准确内容的明确建单授权。未提供时不写入任务或工单。输出会先显示持久化的 task_id、thread_id、operation_id；请保留 task_id。恢复和重放复用原幂等键，不要用新的 `ticket-create` 代替恢复。不同新命令代表新意图，可能创建不同工单；请求幂等不等于按问题文本去重。

`--prepare-only` 可只持久化授权意图，再使用 `resume` 执行。`--user alice` / `--user bob` 是模拟身份，不是生产认证。数据库、索引、模型能力报告及脱敏 trace 默认放在被忽略的 `var/`。

## 接入真实模型

```bash
cp .env.example .env
# 在本地编辑 .env，填写 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL
uv run helpdesk doctor
uv run helpdesk llm-smoke --max-calls 6
uv run helpdesk llm-smoke --streaming --max-calls 6
uv run helpdesk ask "VPN E102，需要补充哪些信息？" --backend live --max-calls 8
```

不要把密钥发到聊天或提交到 Git。冒烟默认最多 5 次请求；开启流式最多 6 次，SDK 自动重试关闭。预算按请求数与输出 token 上限控制；费用未知，不保证固定金额。接口使用 Chat Completions与原生工具调用；官方DeepSeek请求使用 `max_tokens`，其他provider保持 `max_completion_tokens`。Reviewer默认同模型、无推理、4,096 token，配置见[参数说明](docs/reviewer-model-options.md)。不支持的参数或原生 JSON Schema 会明确报告失败，当前不自动切换协议或 JSON mode。报告写入 `var/llm-capabilities.json`。缺配置时退出码为 2，状态保持 pending。

`ask --backend live` 当前是**生成Agent＋按需只读Reviewer**：模型可选查询和澄清，操作型答案先做程序检查再逐项审查；审查与生成共用 `--max-calls`，默认8次，复杂测试可显式增加。事实支持性仍需评测。模型也可以提出结构化工单草稿，应用在用户确认草稿后负责 MCP 写入与恢复。离线后端支持检索演示和手动建单。

## 检索检查

产品类别可以省略，查询将跨VPN、账号和软件资料检索。可用
`helpdesk retrieval-eval --without-product --report var/retrieval-mixed-evaluation.json`
复现无类别过滤的对照验收，详见 [评测规则](data/evaluation/README.md)。

真实中文 CPU embedding 的安装、固定模型下载和独立手写问题验收见 [embedding 接入](docs/embedding.md)。
新增 `embedding-prepare` / `retrieval-eval` 命令；BGE-small CPU 已完成真实索引与 MCP 验证，正文编码后的 12 题开发集 Top-3 命中 6/6、固定保留集 6/6。结果和已知失败样例见 [基线报告](docs/embedding.md)，不外推为生产质量。

```bash
uv run helpdesk retrieve-debug "e102" --os-name "Windows 11" --client-version "2.0"
uv run helpdesk inspect-chunks --parent-id handbook-vpn-2026 --limit 20
```

语料库现在只维护 `data/corpus/manuals/` 中的 16 份 Markdown 手册，不再编写 sections/flows/search JSON。约定一级标题为文档，二级标题为完整业务单元，三级以下为内部步骤；程序根据标题自动生成流程成员与知识块，编码完整正文及必要背景，命中后返回业务单元入口，需要完整操作时调用 `get_business_flow` 按清单读取。公共前言和安全限制继承，各单元系统/版本独立校验。格式见 [手册约定](data/corpus/README.md)。

独立图谱 `data/graph/relations.jsonl` 仍提供10条组件/依赖/影响关系，不从手册复制。构建额外生成 `business-units.json`，可检查自动派生的单元及成员；旧索引必须重新 `build-index`，正在运行的知识 MCP 服务须重启。

原文先按字符及结构分块，真实 BGE-small 再按 tokenizer 对超限块细分（当前52块，最长498 token），搜索受 limit 和字符预算约束；完整读取不受块数限制，超过独立大小上限则明确失败。`complete=true` 只表示取齐约定标题范围，不证明原手册业务语义无遗漏。详见 [检索设计](docs/rag-design.md) 和 [场景覆盖](docs/data-coverage.md)。

可选 `EMBEDDING_BACKEND=bge-cpu` 已显式设置 CPU / FP32 / batch 1，但重依赖尚未安装验证，不提供未经验证的安装承诺；默认不会下载模型。远程 embedding 尚未实现。不要直接沿用 vendor 的 CUDA 安装配置。

## 验证

```bash
bash scripts/verify.sh
```

脚本检查代码格式、项目测试及 Adapt 原有 unittest 回归，使用临时合成数据，无外部模型调用。完整过程见 [测试记录](docs/verification.md)，实施范围见 [状态](docs/status.md)，运行边界见 [技术决策](docs/technical-decisions.md)。

尚未实现：独立Coordinator/Researcher的完整分层编排、跨任务长期记忆和生产负载验收。已有固定检索和Reviewer诊断评测不等于真实企业任务质量验收。当前交付为后续版本提供已测试的执行基础，不宣称生产可用。


## 显式诊断与评测

以下命令会调用付费生成模型；默认离线验证不会执行。原始输入、响应和数据库放在被忽略的var/，不提交Git。

```bash
uv run python -m it_helpdesk.agent_eval --case version-short-reply --case vpn-draft-and-recovery
```

多轮评测使用相同模型和任务记忆对比固定检索、工具调用 Agent、工具调用加 Reviewer。完整用例、评分标准和验证方式见 [Agent 决策评测](docs/agent-decision-evaluation.md)。

```bash
.venv/bin/helpdesk reviewer-eval
.venv/bin/helpdesk reviewer-reliability --repeat 2
```

`reviewer-reliability`默认48次请求，用于相同模型/参数下的冻结旧契约与当前契约对照；属于开发诊断而非盲测。
HTTP冻结重放、推理模式基准与全链路计时脚本见scripts，运行前阅读各脚本的请求次数与费用说明。

历史检索三阶段见[检索状态追踪](docs/retrieval-progress.md)，最新同问题请求用途及耗时见[11月23日全链路测试](docs/full-chain-2026-11-23.md)。
