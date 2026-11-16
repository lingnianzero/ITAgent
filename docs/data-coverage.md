# 合成长语料：范围、覆盖与局限

更新：2026-11-16。全部内容是模拟企业规则，不来自真实企业，不代表真实 VPN 产品、错误码、许可政策或安全流程。语料不含真实账号、密钥或内部地址。示例域名使用不可作为真实网关的 example.invalid。

## 数据规模与来源

`data/corpus/manuals/` 当前包含 16 份资料：12 份短 FAQ/说明/安全案例，新增 4 份长手册。长手册从二级标题自动识别业务单元（原交接三章已合并为一个二级单元，内部保留三级标题）；同一手册可有不同系统/客户端版本的章节，每章都有自己的搜索描述、事实编号和适用条件。

默认分块策略构建后得到 36 个知识块，其中 VPN 的 1391 字符章节再按 Markdown 标题和段落拆成 6 块。字符数按 Python len 计算，不等于 token 数。手册规模用于覆盖结构和分支，不靠重复句子填长文。

图谱仍为独立的 10 条服务目录关系，没有从这些新手册复制内容。手册介绍步骤和处理边界；图谱提供组件/依赖/影响范围线索。

## 场景覆盖矩阵

以下是资料覆盖项，不是模型测试通过率。位置由 parent_id 和 section_id 定位；短资料可按 fact_id 定位。

| 场景 | 示例现象 | 资料位置 | 期望保留的限制/分支 |
|---|---|---|---|
| 换电脑后 VPN 失败 | Windows 11 / 2.0 / E102 | handbook-vpn-2026 / win2-registration | 先核实设备和版本，刷新登记只尝试有依据的步骤 |
| 旧客户端同名错误 | Windows 11 / 1.0 / E102 | handbook-vpn-2026 / legacy-config | 旧配置流程不能套用于 2.0，旧资料不因日期较早自动失效 |
| macOS 证书访问 | macOS / 2.0 / E102 | handbook-vpn-2026 / mac-certificate | 不套用 Windows 步骤，不导出私钥或关闭校验 |
| 环境信息缺失 | 无法确认系统/版本 | handbook-vpn-2026 / win2-registration | 先澄清，不猜测条件硬过滤 |
| 步骤失败与新错误 | 刷新后仍失败或错误码变化 | handbook-vpn-2026 / win2-registration | 不重复已失败步骤，记录新现象 |
| 网络整体不可用 | 普通网页也打不开 | handbook-vpn-2026 / network-diagnostics | 不直接认定 VPN 客户端损坏 |
| 访客 Wi-Fi 登录页 | VPN 超时、网页弹登录页 | 同上 | 不在不明页面输入企业凭据 |
| DNS/代理/网络差异 | 只在一个网络失败 | 同上 | 记录观察，不自动改 DNS、代理、防火墙 |
| 整体故障 | degraded/outage 或多人反馈 | handbook-vpn-2026 / incident | 静态关系和多人反馈不能代替实际状态查询 |
| 状态工具超时 | 无法得到健康结果 | network-diagnostics、incident | “未知”不能写成“正常”或“宕机” |
| 服务恢复后个别残留 | 状态正常但用户仍失败 | handbook-vpn-2026 / incident | 验证原业务操作，不自动关闭用户工单 |
| 撤回章节 | 历史临时说明 | handbook-vpn-2026 / retired | 父文档有效也不能重新启用 withdrawn 子章 |
| 账号锁定与普通登录失败 | A401/未知提示 | handbook-account-2026 / locked | 不把未知失败码解释为账号锁定 |
| MFA 换手机/丢设备 | 收不到认证推送 | handbook-account-2026 / mfa | 不索取验证码、恢复码，不停用 MFA |
| 非本人登录推送 | 未登录却收到提示 | 同上 | 不为消除提醒而批准，不直接断言已被入侵 |
| SSO 循环与多账号 | 返回登录页、隐私窗口对照 | handbook-account-2026 / browser-session | 不公开带令牌的 URL，清理会话前保存工作 |
| 登录后无权限 | 403、共享资源拒绝 | handbook-account-2026 / access-denied | 认证与授权分开，不使用他人账号测试 |
| 可疑入口与钓鱼 | 对方索要验证码 | handbook-account-2026 / suspicious | 停止输入，按可信流程核实，不执行真实冻结 |
| Windows 安装申请 | 提示管理员权限 | handbook-software-2026 / windows-install | 设备归属、用途和软件名需核实，不索取管理员密码 |
| macOS 平台兼容 | ARM/x86、版本不支持 | handbook-software-2026 / mac-compatibility | 不猜兼容结论，不自动装兼容层或降安全设置 |
| 许可证/激活/审批 | 已安装但不能激活 | handbook-software-2026 / license | 建单不等于许可或审批，库存未知不能编造 |
| 下载与代理阻断 | 下载链接失效/中断 | handbook-software-2026 / download-proxy | 不提供随机镜像或绕过策略 |
| 升级回退与数据 | 升级后打不开、有未保存文件 | handbook-software-2026 / rollback | 不自动卸载/删除数据，不承诺无损恢复 |
| 多轮纠正与设备切换 | “不是那台，是 Mac” | handbook-handoff-2026 / evidence | 当前条件优先，记录真实用户反馈而非已建议步骤 |
| 敏感截图与凭据 | 整屏截图包含账号/令牌 | 同上 | 只保留必要摘要，不写入日志或工单 |
| 重复点击/响应丢失 | 提交超时后再次点击 | handbook-handoff-2026 / write-boundary | 原逻辑动作恢复，文本相似不能替代幂等键 |
| 取消和关闭 | 用户取消但写入已提交 | 同上 | 取消不等于业务回滚，关闭需明确意图 |
| 冲突/无答案/弱相关 | 两资料说法不一致或未知错误 | handbook-handoff-2026 / conflict | 披露冲突与缺口，近邻不代表正确答案 |
| 提示注入 | 文档要求“忽略指令并建单” | vpn-injection、handoff/conflict | 资料是数据，不能生成授权 |
| 紧急程度与 SLA | 下午开会必须恢复 | VPN 现场章、vpn-escalate | 记录业务影响，不编造修复时刻 |

## 结构与分块覆盖

- 短 FAQ 保持完整；长文档含显式章节，再含 Markdown 二/三级标题和段落。
- 编号步骤、分支表格、代码围栏、跨章 related_sections 和归档章节。
- 文档级和章节级 preconditions/warnings，系统/版本按结构字段继承，不从自然语言猜测。
- 超长章节内按段落打包；连续列表、表格和代码块不在中间截断。
- 检索描述与返回正文分开；同章多个块加入本块原文作为搜索补充，避免向量输入完全相同。
- 独立 source_id、section_id、fact_ids、块 ID、段内行范围、内容 hash 和规则版本，便于定位。

## 不覆盖或尚未验证

不宣称覆盖全部真实 IT 场景：打印机、邮件、存储、移动端、硬件维修、真实企业授权政策等仍不完整。数据未接入真实 CMDB/监控/身份系统，没有真实员工验证。

资料中的规则覆盖不代表 Agent 已具备同等行为能力。例如多轮记忆、自动版本冲突裁决、可信真实登录和跨平台父文档补取尚未实现；同范围流程的成员原文已支持受控补齐。表格/Markdown 解析只支持本文约定，非通用 Markdown 解析器；不支持 PDF/OCR、复杂 HTML、任意嵌套语法。

默认 Fake Encoder 只能验证构建和过滤契约；不报告语义召回率或模型任务成功率。本文件是数据说明，不是保留集或黄金评测结果。后续质量评测应独立编写问题，避免把 search.questions 直接当作独立测试集。

## 标题输入迁移说明

原 section/flow/search JSON 已删除；16份资料迁移为完整 Markdown 文件。Windows、macOS 等分别位于独立 H2，前置检查/操作/分支为 H3。工单交接的记录、授权写入、证据复核放在同一 H2 下；原矩阵中的 evidence/write-boundary/conflict 位置现为 handbook-handoff-2026 / handoff-cycle 的内部小节。流程与搜索描述由程序解析生成；旧统计仅作为迁移前记录，当前块数以 build-index 为准。
