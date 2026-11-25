# 当前架构

```mermaid
flowchart TD
  CLI[CLI] --> HELP[Helpdesk]
  WEB[Web / Starlette] --> HELP
  HELP --> APP[Application / 持久授权意图]
  APP --> GRAPH[LangGraph + SQLite checkpoint]
  GRAPH --> CLIENT[MCP SDK client]
  HELP --> READ[只读 Agent]
  READ --> MEMORY[TaskMemory / Application SQLite: task_turns]
  MEMORY --> DRAFT[LLM 提案及任务记忆 / 待确认草稿]
  DRAFT --> CONFIRM[用户确认 task_id 和 draft_id]
  CONFIRM --> APP
  READ --> CLIENT
  CLIENT --> BIZ[Business stdio MCP]
  CLIENT --> KNOW[Knowledge stdio MCP]
  BIZ --> AUTH[Application DB 中归属和授权核验]
  BIZ --> SERVICE[业务 Service]
  SERVICE --> DB[Business SQLite: 工单 + 事件 + 幂等账本]
  KNOW --> ADAPT[search_knowledge: Adapt graph + exact vector]
  KNOW --> FULL[get_business_flow: 按版本读取全部单元成员]
  ADAPT --> EXPAND[搜索命中片段与流程入口]
  FULL --> VERIFY[成员 / 适用性 / 完整响应大小校验]
  VERIFY --> EVIDENCE
  EXPAND --> EVIDENCE[源块证据 + 完整性和缺口]
  CORPUS[完整 Markdown 手册] --> INGEST[标题层级解析 / 业务单元派生 / 分块]
  INGEST --> VECTOR[文字向量索引]
  TOPOLOGY[独立服务目录关系 JSONL] --> KG[关系图谱 + 来源映射]
  VECTOR --> ADAPT
  KG --> ADAPT
```

任务与线程各有独立 UUID；新 CLI 进程使用 task_id 验证用户归属后获取原线程恢复。当前一个任务最多有一个建单动作，后续新动作需扩展槽与数据契约。应用从模型、MCP 和 UI 解耦；Web 和 CLI 经 Helpdesk 共享问答与写入入口。只读 Agent 按已完成轮次持久化，授权后的写入由 Application 执行。

任务记忆与写入执行共享 `task_id`、归属校验和任务锁。每轮成功问答落一条 SQLite 记录，含用户原话、答复、证据编号、事实投影和可选的用户操作结果。读取取当前设备的首轮、近期 4 轮和最近 12 条明确登记的操作。模型上下文另有文本长度限制。设备/系统纠正或显式重置开启新版本，上一版本留在数据库供用户查看。证据原文预览和可登记的步骤与轮次一起持久化。工具观察和完整证据在每轮重新取得，历史答复只作为理解追问的上下文。问答按已完成轮次恢复，写入节点仍由原有 LangGraph checkpoint 恢复。

数据库表结构由 storage.initialize_databases 显式初始化，与用户身份无关；BusinessService 和 TaskStore 构造函数不再建表。init-db 命令和应用启动入口调用初始化函数，每个数据库初始化一次，不按 alice/bob 重复执行。seed-demo 保留为兼容别名。

设备上下文切换后，问答停用按账户查询设备的工具。当前设备的事实来自该上下文内用户提供的信息，知识与服务状态仍可查。Web 在本机运行，默认使用演示身份 `alice`。配置账号后，服务端会话决定当前登录身份，再将身份传到应用层与业务 MCP。共享知识索引，任务及工单按账号归属隔离。管理员在单独的账号数据库新增和停用身份；停用状态在下一次会话请求中生效。

建单草稿与成功问答同事务保存，用户在 Web 或通过 `ticket-confirm` 确认指定草稿。应用在任务锁内核对归属与草稿是否仍是最新轮次，并在单个事务中写入绑定 payload 的授权动作与草稿关联。之后复用原执行图和 MCP 幂等账本。模型工具列表保持只读权限。

写入状态：prepared → dispatched → succeeded / failed；断连或取消后记录 unknown。进程突然终止可能留下 dispatched，恢复时同样按原键重试。响应丢失时不生成新键。

MCP 业务进程绑定用户；知识进程只读。子进程环境变量采用白名单，不传 LLM key；服务器使用 _env_file=None，避免读取项目 .env。stdout 只承载 MCP 协议，日志在 stderr。

任务锁使用 Linux flock 非阻塞锁，按任务区分，进程死亡由操作系统释放。业务乐观更新用带 expected_version 的 SQL 条件更新，事件与更新同事务提交。评论与状态转换已在 service 层实现并测试，尚未接入授权动作账本与 MCP，因此当前不对 Agent 暴露。


2026-11-19：在线知识工具已拆为搜索与完整业务单元读取。搜索不自动补取，完整读取无块数上限，
超过独立响应大小保护时全部失败。两种结果进入live会话证据去重；
模型声明的procedure答复在最终提交时检查完整读取证明。详见business-flow-read.md。


2026-11-19：live问答增加独立Reviewer调用，仅接收候选、完整相关证据、用户原问题及明确来源的业务观察；
只有submit_review工具，无写权限。procedure审查反馈可驱动一次修订/补查，失败回退原文。
生成角色与审查角色共享调用预算，不共享无限历史；当前未引入独立Researcher和多角色checkpoint。
