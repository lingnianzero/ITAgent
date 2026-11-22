# 当前架构

```mermaid
flowchart TD
  CLI[CLI] --> APP[Application / 持久授权意图]
  APP --> GRAPH[LangGraph + SQLite checkpoint]
  GRAPH --> CLIENT[MCP SDK client]
  CLI --> READ[只读 Agent / 检索调试]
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

任务与线程各有独立 UUID；新 CLI 进程使用 task_id 验证用户归属后获取原线程恢复。当前一个任务最多有一个建单动作，后续新动作需扩展槽与数据契约。应用从模型、MCP 和 UI 解耦；目前写执行已通过 Application，CLI 的只读 Agent 尚未迁移进完整任务图。

数据库表结构由 storage.initialize_databases 显式初始化，与用户身份无关；BusinessService 和 TaskStore 构造函数不再建表。init-db 命令和应用启动入口调用初始化函数，每个数据库初始化一次，不按 alice/bob 重复执行。seed-demo 保留为兼容别名。

写入状态：prepared → dispatched → succeeded / failed；断连或取消后记录 unknown。进程突然终止可能留下 dispatched，恢复时同样按原键重试。响应丢失时不生成新键。

MCP 业务进程绑定用户；知识进程只读。子进程环境变量采用白名单，不传 LLM key；服务器使用 _env_file=None，避免读取项目 .env。stdout 只承载 MCP 协议，日志在 stderr。

任务锁使用 Linux flock 非阻塞锁，按任务区分，进程死亡由操作系统释放。业务乐观更新用带 expected_version 的 SQL 条件更新，事件与更新同事务提交。评论与状态转换已在 service 层实现并测试，尚未接入授权动作账本与 MCP，因此当前不对 Agent 暴露。


2026-11-19：在线知识工具已拆为搜索与完整业务单元读取。搜索不自动补取，完整读取无块数上限，
超过独立响应大小保护时全部失败。两种结果进入live会话证据去重；
模型声明的procedure答复在最终提交时检查完整读取证明。详见business-flow-read.md。


2026-11-19：live问答增加独立Reviewer调用，仅接收候选、完整相关证据、用户原问题及明确来源的业务观察；
只有submit_review工具，无写权限。procedure审查反馈可驱动一次修订/补查，失败回退原文。
生成角色与审查角色共享调用预算，不共享无限历史；当前未引入独立Researcher和多角色checkpoint。
