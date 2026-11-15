# 企业 IT 服务台 Agent

基于合成企业资料的本地工程原型。当前已落地 CLI、真实 stdio MCP、Adapt 检索桥接、SQLite 工单幂等账本和 LangGraph 重启恢复骨架。**目前不是完整 v1.0；真实模型与真实语义检索仍待验证。**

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

不要把密钥发到聊天或提交到 Git。冒烟默认最多 5 次请求；开启流式最多 6 次，SDK 自动重试关闭。预算按请求数与输出 token 上限控制；费用未知，不保证固定金额。接口使用 Chat Completions、原生工具调用和 `max_completion_tokens`。不支持的参数或原生 JSON Schema 会明确报告失败，当前不自动切换协议或 JSON mode。报告写入 `var/llm-capabilities.json`。缺配置时退出码为 2，状态保持 pending。

`ask --backend live` 当前是**只读单 Agent 基线**：模型可选查询和澄清，引用 ID 经程序核验；事实是否被证据支持仍需评测。写入通过独立显式授权 CLI 执行，模型自主建单尚未接通。没有配置真实模型时请使用离线模式。

## 检索检查

```bash
uv run helpdesk retrieve-debug "e102" --os-name "Windows 11" --client-version "2.0"
```

12 条合成事实覆盖 VPN 版本差异、整体故障、账号、软件、撤回资料及注入示例。数据改变后必须重建索引。当前自然语言入口使用明确标记的确定性实体链接器；模型 schema-3.0 规划器待实现。

可选 `EMBEDDING_BACKEND=bge-cpu` 已显式设置 CPU / FP32 / batch 1，但重依赖尚未安装验证，不提供未经验证的安装承诺；默认不会下载模型。远程 embedding 尚未实现。不要直接沿用 vendor 的 CUDA 安装配置。

## 验证

```bash
bash scripts/verify.sh
```

脚本检查代码格式、项目测试及 Adapt 原有 unittest 回归，使用临时合成数据，无外部模型调用。完整过程见 [测试记录](docs/verification.md)，实施范围见 [状态](docs/status.md)，运行边界见 [技术决策](docs/technical-decisions.md)。

尚未实现：分层多 Agent、多轮排障状态、长期记忆、Streamlit UI、检索与任务质量评测、负载报告。当前交付为后续版本提供已测试的执行基础，不宣称生产可用。
