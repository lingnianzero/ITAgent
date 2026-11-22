# 企业 IT 服务台 Agent

基于合成企业资料的本地工程原型。当前已落地 CLI、真实 stdio MCP、Adapt 检索桥接、SQLite 工单幂等账本和 LangGraph 重启恢复骨架。**目前不是完整 v1.0；真实 CPU embedding 已完成小样本检索验收，真实生成模型工具链路已实测，答案证据支持性与JSON Schema兼容性仍待改进。**

当前功能、验证结果和风险见[当前开发进度报告](当前开发进度报告.md)，本轮发布范围见[新增进度报告（2026-11-23）](docs/新增进度报告-2026-11-23.md)。

当前live问答包含生成角色和按需只读Reviewer，两者共用同一模型与任务预算；Reviewer逐项核对候选并可驱动一次修订。
搜索只返回片段及流程入口，完整操作通过get_business_flow读取全单元；程序维护原文编号、会话去重及事实编号账本。
审查失败可回退原文，批准不等于全部事实正确。核心设计见[流程读取](docs/business-flow-read.md)、[最新审查对照](docs/reviewer-reliability.md)、[事实编号](docs/fact-references.md)。

## 快速运行（WSL2）

Python 3.11 或 3.12，uv。仓库内附带独立 Adapt 快照，不需要 Windows 原路径。

工具与项目环境分开管理：uv、uvx 和可选的 GitHub CLI 安装在用户级 `~/.local/bin/`；项目只使用 uv 管理的 `.venv/` 保存 Python 依赖。无需激活虚拟环境，直接执行 `uv run` 即可。新机器请先按 [uv 官方说明](https://docs.astral.sh/uv/getting-started/installation/) 安装 uv，GitHub CLI 不参与软件运行。

若旧终端仍显示 `(.bootstrap)`，先运行 `deactivate`，再运行 `hash -r` 刷新命令路径。当前机器工具已迁移至 `~/.local/bin/`；若终端找不到命令，执行 `export PATH="$HOME/.local/bin:$PATH"`，或重新打开登录终端。

```bash
uv sync --locked --group dev
uv run helpdesk doctor
uv run helpdesk init-db
uv run helpdesk build-index
uv run helpdesk mcp-smoke
uv run helpdesk ask "VPN E102，Windows 11，客户端 2.0" --backend fake
```

依赖首次安装需要网络；普通运行和测试不需要外部模型。默认 Fake Encoder 只验证契约，不能据此判断语义检索质量。`ask --backend fake` 是确定性证据展示，不是自主 Agent。`doctor` 的 `project_environment: true` 表示当前使用项目 `.venv`。

`init-db` 只初始化两个 SQLite 数据库的五张表，不创建用户或插入业务记录，可重复执行且保留已有记录。旧命令 `seed-demo` 保留为兼容别名。服务对象构造不再隐式建表，应用启动入口显式初始化数据库。

## 建单与恢复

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

`ask --backend live` 当前是**生成Agent＋按需只读Reviewer**：模型可选查询和澄清，操作型答案先做程序检查再逐项审查；审查与生成共用 `--max-calls`，默认8次，复杂测试可显式增加。事实支持性仍需评测。写入通过独立显式授权 CLI 执行，模型自主建单尚未接通。没有配置真实模型时请使用离线模式。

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

尚未实现：独立Coordinator/Researcher的完整分层编排、持久多轮排障、长期记忆、Streamlit UI和生产负载验收。已有固定检索和Reviewer诊断评测不等于真实企业任务质量验收。当前交付为后续版本提供已测试的执行基础，不宣称生产可用。


## 显式诊断与评测

以下命令会调用付费生成模型；默认离线验证不会执行。原始输入、响应和数据库放在被忽略的var/，不提交Git。

```bash
.venv/bin/helpdesk reviewer-eval
.venv/bin/helpdesk reviewer-reliability --repeat 2
```

`reviewer-reliability`默认48次请求，用于相同模型/参数下的冻结旧契约与当前契约对照；属于开发诊断而非盲测。
HTTP冻结重放、推理模式基准与全链路计时脚本见scripts，运行前阅读各脚本的请求次数与费用说明。

历史检索三阶段见[检索状态追踪](docs/retrieval-progress.md)，最新同问题请求用途及耗时见[11月23日全链路测试](docs/full-chain-2026-11-23.md)。
