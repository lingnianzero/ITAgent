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
