# A401 账号锁定与双用户演示

同一套知识 MCP、任务记忆和工单授权同时支持 VPN 与账号。账号续问使用 A401 专用手册。用户登记实际结果后，系统才把入口确认或恢复失败用作本轮决策。程序指定的手册 ID 仍需用当前索引完整读取并校验引用。其余问题进入通用 Agent。

## 浏览器演示

1. 在本地 `.env` 为 `DEMO_ALICE_PASSWORD` 和 `DEMO_BOB_PASSWORD` 设置两个不同的密码，然后运行 `uv run helpdesk build-index` 和 `uv run helpdesk web`。配置生成模型后可演示从对话到拟单的完整路径。
2. 在两个浏览器配置文件或普通窗口与隐私窗口分别登录 `alice` 和 `bob`。Alice 创建 VPN 任务。Bob 新建任务，发送「登录公司账号报错 A401，提示账号锁定。先记录，暂不提供操作建议。」
3. Bob 发送「还是不行」，系统会追问登录入口。按提示登记「已确认公司门户的自助恢复入口」，点击「已完成」。系统给出带手册出处的建议。
4. 登记「尝试自助恢复」和「已试，失败」。系统建议转人工。再发送「请为这次 A401 账号锁定拟工单」，核对草稿后确认。
5. 切回 Alice 的浏览器查看任务列表。Bob 的账号任务、草稿与工单都归 Bob 所有。两边可以查询同一套知识。

密码通过本地配置提供。登录会话存在服务端，退出或重启 Web 后重新登录，已保存的任务仍可续聊。在没有已配置账号的目录中，密码留空可使用单用户本地演示模式。新增与停用账号见 [账号管理](account-management.md)。

## 实验设计和结果

冻结的三个两轮用例末轮均为「还是不行」。只改变结构化的排障记录。首轮由同一真实模型处理，两次运行均使用本地 BGE、SQLite 与真实 stdio MCP。

| 记录状态 | 通用 Agent 基线 | 改动后 |
|---|---|---|
| 登录入口未确认 | 追问登录入口 | 追问入口，提示提供脱敏报错 |
| 可信自助入口已确认 | 继续追问具体操作，未给恢复建议 | 引用手册，建议从已确认入口自助恢复 |
| 自助恢复已失败 | 直接拟单 | 引用手册建议转人工，等用户另行请求拟单 |

完整通过从 **1/3 到 3/3**。改动后的三个续问均无需模型调用。结果仅覆盖当前手册与冻结用例。双用户验收还核对了未登录访问、越权读取、越权确认和越权恢复。Bob 明确请求草稿后仍是零写入，确认后有一张工单，恢复返回同一结果。

```bash
uv run python -m it_helpdesk.agent_eval \
  --dataset data/evaluation/account-followups-v1.jsonl --mode tool_agent \
  --report var/account-followups-final.json

uv run python scripts/verify-web-demo.py --scenario account_multiuser \
  --report var/account-multiuser-verification-final.json
```

上述命令使用配置的真实生成模型，产生模型请求费用。双用户脚本使用临时账号密码、索引和数据库。
