# 验证记录

环境：2026-11-15，WSL2 Linux，Python 3.12.3；依赖精确版本见 uv.lock。

## 项目测试

命令：`bash scripts/verify.sh`，其中包含：

- `ruff check .` / `ruff format --check .`：检查项目代码；排除 vendor 与环境目录。
- `pytest -q`：业务事务/幂等并发、用户隔离、版本竞争、原子索引发布、版本过滤、上下文、授权篡改、trace 脱敏、模型预算与模拟 HTTP SDK 协议。
- `python -m unittest discover -s vendor/adapt/tests -t vendor/adapt -q`：Adapt 原回归。

最终运行结果见下方追加记录。

## 恢复测试的实际边界

恢复测试从独立 CLI 进程启动执行，使用实际 stdio MCP 子进程和临时 SQLite 文件：

1. after-prepare：持久化授权意图后，派发前执行器 os._exit，重启 CLI 后建单成功。
2. after-commit：业务 MCP 提交工单+账本后 os._exit，响应丢失；应用保存 unknown。新执行器重试复用原键，返回同一工单。
3. after-result：执行器收到工具结果、保存动作成功和后续 checkpoint 之前 os._exit；新执行器恢复，数据库中仍只一张工单。
4. 另测完成后显式重放原任务，动作标识和工单编号不变。

断言检查工单条数、operation_id、idempotency_key、动作状态及恢复返回编号。不是仅模拟异常或对象重建。

## CLI 冒烟

seed-demo、build-index、mcp-smoke 已实际执行，发现 6 个 MCP 工具，设备/服务状态/知识查询成功。默认使用 12 条合成事实和 Fake Encoder。

llm-smoke 已实际执行，缺配置时返回 pending、退出码 2；没有发出外部模型请求。模拟 HTTP 测试只验证已安装适配器契约，不证明真实 provider 或模型能力。真实 BGE 测试跳过，未进行真实语义评测。

## 实施中发现并修复

- Adapt 初次快照缺旧测试引用的 export/tomato_triples.tsv：补齐来源与摘要后，81 项回归中 80 通过、1 个真实 BGE 测试跳过。
- 模拟协议测试暴露配置赋值绕过 SecretStr：启用配置 assignment 校验后，通过该测试。
- Ruff 初次全目录扫描覆盖了 .venv：改为 extend-exclude 保留默认环境排除；未对依赖源码执行自动修复。
- 图谱证据恢复来源后，重新按最终 evidence 列表装配 context，防止 limit 与上下文不一致。

## 最终统一验证结果

`bash scripts/verify.sh` 退出码 0：Ruff 检查通过，26 个文件格式检查通过；项目测试 **31 passed**；Adapt **Ran 81 tests, OK (skipped=1)**。项目测试全部使用离线/模拟模型，无真实模型费用。

## 工具环境整理后的回归（2026-11-15）

将 uv、uvx、GitHub CLI 迁移到 ~/.local/bin，逐个核对迁移前后文件 SHA-256 一致后删除临时 .bootstrap。GitHub 凭据助手路径同步更新；项目依赖仍由 .venv 管理。

`uv run --no-sync helpdesk doctor` 显示 `uv_on_path: true`、`project_environment: true`，没有虚拟环境不匹配警告。`bash scripts/verify.sh` 退出码 0：Ruff 检查通过，27 个文件格式检查通过，项目 **31 passed**，Adapt **81 项中 80 通过、1 跳过**。旧交互终端若仍激活 .bootstrap，须自行执行 deactivate 和 hash -r。

## 数据库初始化重构回归（2026-11-15）

新增 init-db，保留 seed-demo 兼容别名。数据库初始化不再通过创建不同用户的服务对象触发；应用入口显式初始化。新增测试验证服务对象构造不创建数据库、初始化五张空表、重复执行两个命令均保留已有工单与事件。

Ruff 检查和格式检查通过。受限沙箱内 MCP 初始化出现超时；在与之前验收一致的正常执行环境重跑，项目测试 **33 passed in 28.91s**，覆盖真实 MCP 和故障恢复。未修改 Adapt 算法或依赖，未调用外部模型。
