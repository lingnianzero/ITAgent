# 回答范围与三类审查问题

更新：2026-11-22。本轮只调整回答范围、审查问题分类和相应路由。完整业务单元仍一次性交给Reviewer，没有筛选上下文、自动补材料或新增长期状态。

## 回答范围

submit_answer增加response_scope及scope_description。范围取值：

| 值 | 用途 |
|---|---|
| judgment | 回答一个判断，例如是否重复刷新 |
| next_step | 说明当前下一步，不展开所有后续步骤 |
| full_procedure | 用户要求的完整流程 |
| explanation | 普通解释 |
| clarification | 向用户确认信息 |

默认explanation保持非操作型旧调用兼容。启用审查的procedure提交必须选择judgment/next_step/full_procedure，并填写非空范围说明，否则RESPONSE_SCOPE_REQUIRED，尚不会消耗审查调用。

Reviewer收到scope_contract、候选和用户原问题，必须对照用户要求核查范围；不能盲信生成者缩小范围而逃避完整请求。局部问题不因未复述无关后续工单/升级步骤而自动拒绝；当前动作的必要前提、警告、适用条件和分支仍必须检查。程序不自动理解范围声明是否符合原问题，这部分仍由模型判断。

## 三类问题与确定性路由

每条issue新增必填category。保留severity表示严重程度，kind表示问题类型，category才决定是否阻断。

| category | 意义 | 处理 |
|---|---|---|
| blocking | 已识别的错误或当前建议所必需条件遗漏 | verdict=revise，要求修订 |
| context_needed | 现有材料/事实不足以判断，需说明缺什么及理由 | 无blocking时verdict=clarify，反馈REVIEW_CONTEXT_REQUIRED |
| suggestion | 不影响当前回答成立的措辞、排版或可选补充 | 无其他类别时verdict=approve，建议保存在reviews中，不强制返工 |

组合优先级blocking→context_needed→suggestion。只有suggestion或没有问题都允许approve；若approve含阻断项、纯建议却revise、context_needed却直接approve等，Pydantic会拒绝审查输出，按既有无效审查策略回退原文，不能放行。

错误严重度error不能归为suggestion；unsupported/applicability/repeated_failed_step/false_execution这些关键问题类型也不能降为suggestion。可选上下文说明应使用other等非关键类型，不能为取得通过率把版本不符或无依据动作改称建议。warning仍可blocking，例如当前动作缺少必要分支。

context_needed只表示疑似信息不足，不自动证明资料缺失。完整原文已经提供；主Agent可以在既有工具和预算内核查实时状态、补查或询问用户。没有新增Reviewer自己取上下文的工具，也不会自动按缺口裁剪/补片段。最多一次修订、两次审查及原文兜底保持，不能无限补查。

## 与此前区别

此前approve要求issues为空，任何warning也导致返工；审查提示同时要求全面核对整套流程，容易要求局部答案无限扩写。现在范围明确、建议可随批准保留，未知与错误分开。不能据此保证模型不再误分类；严重错误也可能被模型错误地标为other，这不是程序能完整解决的语义判断。

搜索、完整读取、原文编号、证据ID校验、权限、MCP工具、索引与输入预算均不变。Reviewer仍收到声明业务单元的全部缓存原文及直接引用解析结果，测试检查没有删掉未引用成员。

## 测试与真实观察

新tests/test_review_scope.py覆盖五种范围、三类路由、关键错误不可降级、混合类别、空批准及完整原文仍交付。tests/test_reviewer.py扩展实际ask模拟循环：只有建议一审即放行、缺上下文反馈后可修订、缺范围先修正再审。原修订/回退/预算/错误测试保留。

固定旧评测集不改问题、标签或原文；显式为候选增加next_step范围说明。选3题做真实deepseek-flash审查，每题1次请求：

- valid-next-step：仍revise，包含blocking/context_needed/suggestion。审查认为“进入补查”不够具体，且缺少新设备条件确认。部分意见是否过严仍待人工核对。
- unsupported-relogin：revise，新增无依据动作与不实恢复承诺被归blocking，未放行。
- valid-information：审查输出未通过结构契约验证（ValidationError），无法作为有效批准。

两个预期正例均未放行，1个故意错误被拦截，按固定标签1/3符合，无效审查1次；不宣称误拒率或正确率提升。原先7题与本次3题不可直接比较总准确率；仅对相同三个ID做个案对照，原先均revise，本次没有新增正例批准。

具体耗时与逐题问题见[review-scope-verification.json](review-scope-verification.json)。旧schema没有category，不能直接重放旧冻结输入并按新契约解释；需重新生成工具schema。本轮真实请求3次，无建单，费用未知。

## 后续判断

程序层已实现“局部范围明确”和“非阻断建议允许通过”，避免纯建议在路由上必然触发额外两次调用。这是可控测试证明的改进；真实模型尚未证明减少误拒或缩短耗时。下一步应复核正例适用范围和模型分类标准，区分真正缺条件与不必要扩写，而不是进一步删除完整上下文或放松关键错误校验。

最终完整回归：显式启用本地真实BGE-small，**202项通过（59.70秒）**，比此前185项增加17项；
Adapt80通过/1跳过（BGE-M3），Ruff及格式检查通过。回归未额外调用付费生成模型。
