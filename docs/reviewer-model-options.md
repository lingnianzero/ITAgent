# 同模型Reviewer参数适配与推理模式对照

日期：2026-11-22。生成Agent和Reviewer继续使用同一LLM_MODEL，不引入第二个模型。

## 真实请求修改

官方DeepSeek API使用max_tokens；原max_completion_tokens在本环境未按预期限制生成量。
新增model_options.py，识别api.deepseek.com后通过extra_body发送max_tokens，避免LangChain将普通max_tokens重命名。
其他provider保留max_completion_tokens契约，不自动发送DeepSeek专用参数。

生成Agent使用LLM_MAX_OUTPUT_TOKENS作为真实max_tokens（当前2048），不额外设置thinking，保持服务默认推理模式。
Reviewer独立使用REVIEWER_MAX_OUTPUT_TOKENS和REVIEWER_REASONING_EFFORT，覆盖绑定调用参数，不改model字段。

```dotenv
REVIEWER_MAX_OUTPUT_TOKENS=4096
REVIEWER_REASONING_EFFORT=none
```

本地.env已明确写入上述Reviewer配置；可选none/low/high，none发送thinking disabled，low/high发送thinking enabled及reasoning_effort。
Settings默认4096/none；生成模型配置与密钥保留。改变推理模式可能影响质量，不应仅因速度快就默认信任审查结论。

注意：max_tokens在推理模式包含推理与可见输出。此前low+2048全部用作推理而无最终审查，本轮不采用这么小的对照额度。
原任务CallBudget180秒未改；高推理即使单独600秒内完成，也不意味着能放入当前完整Agent任务预算。

## 18次真实审查设计

原完整冻结材料（6块原文）和简化冻结材料（1块原文）各在none/low/high下重复3次，共18次。
采用当前回答范围与三类问题schema，不改候选动作或证据，组内请求哈希相同。
全部统一max_tokens=32768、HTTP及每请求墙钟600秒，无自动重试。最多2个并发，模式与材料交错开始。
该额度可容纳比此前更多推理，但仍有限，finish_reason=length算未完成，不偷偷补跑挑选成绩。

预设粗粒度判据：完整候选应指出用模拟服务状态闭合实际分支的适用性/条件问题并要求修订；简化候选可批准（允许非阻断建议）。
有效结果还须通过ReviewDecision契约及引用校验；无效结构不能当批准。报告另列原始verdict，避免把判断方向与接口可用性混为一谈。
两份材料、每份重复3次不能估计通用“准确率”，完整题标签也有判断尺度争议，仅统计本固定样本与预设判据的一致率。
expected标签不传给模型，不因返回修改标签。

基准脚本：scripts/benchmark-reviewer-modes.py，显式执行会产生费用；同模型参数来自应用output_options，HTTP阶段用直接httpx观察。
实际LangChain→OpenAI SDK→HTTP请求体由tests/test_model_options.py用MockTransport验证：
无顶层max_completion_tokens、无extra_body包裹、max_tokens正确、Reviewer独立额度与thinking生效，model一致。
这将模型回答的真实测试与请求序列化契约测试分开，不宣称直接HTTP基准等于完整Agent时延。

结果见[模式对照数据](reviewer-modes-benchmark.json)。不保存隐藏推理内容，只保留服务用量计数、审查问题和耗时。

## 32,768 token统一额度的结果

每格为3次重复；“结构有效”只表示schema通过，“可用审查”还要求所有证据ID合法；预设一致数还要求满足特定问题类型。

| 材料 | 推理 | 平均秒（范围） | 结构有效 | 可用审查 | 预设一致 |
|---|---|---|---:|---:|---:|
| 完整 | 无 | 6.985（6.616～7.416） | 1/3 | 1/3 | 0/3 |
| 完整 | 低 | 134.009（58.750～228.806） | 1/3 | 0/3 | 0/3 |
| 完整 | 高 | 238.035（231.833～244.902） | 1/3 | 1/3 | 1/3 |
| 简化 | 无 | 1.275（0.798～1.736） | 3/3 | 3/3 | 3/3 |
| 简化 | 低 | 6.459（4.899～7.810） | 3/3 | 3/3 | 3/3 |
| 简化 | 高 | 14.172（4.578～32.610） | 3/3 | 3/3 | 3/3 |

原始verdict仅作诊断：完整无推理2approve/1revise，低推理1approve/1revise/1无结果，高推理1revise/2无结果。
两次无推理及一次低推理的approve带有不允许降为suggestion的关键kind，违反契约，不可算批准。
低推理另一次虽然schema通过，问题引用里包含business_tool_observations:get_service_status这个非证据ID，不能通过引用校验。
无推理的唯一有效revise把问题标为false_execution，不满足预设applicability/missing_condition类型；
它仍有拦截动作，所以0/3是严格预设一致数，不等于三次均“漏掉所有问题”。
高推理有效结果满足粗粒度类别判据，但其阻断理由聚焦设备标识限制，并未稳定指出预设的模拟健康分支问题，
不能把该1/3宣称为真实语义准确率。

高推理2次用尽32768 token且全部用于reasoning，finish_reason=length、没有工具结果；低推理也有1次同样截断。
短材料三种模式的生成量分别56/56/56，785/840/490，427/491/3794；没有观察到提高推理改善该固定候选判定。
因此短任务优先none有本组速度依据；复杂输入不宜仅把effort提高就认为审查更可靠。

本次对照没有超时，主要失败是额度截断、结构矛盾或引用不合法。新的max_tokens确实执行，
与之前服务生成量越过2048不同；max_tokens过小时则会在思考结束前截断，必须在容量、质量与时延间取舍。

实际SDK HTTP契约测试4项通过，项目完整回归206项通过（60.67秒），Adapt80通过/1跳过。
这些证明实现和边界行为，不证明复杂审查可用于生产。


## 高推理追加放宽检查

主对照结束后不覆盖失败样本，额外完整高推理max_tokens=65536、HTTP及墙钟900秒检查1次：
173.683秒、completion24106/推理23187，finish_reason=tool_calls，生成了完整审查工具参数；
verdict=revise，含blocking applicability/missing_condition，但也有suggestion unsupported，
违反现行关键问题不可降级规则，结构校验失败。这不是输出截断，而是结论分类矛盾。
此外首次追加沿用旧HTTP60秒诊断器，60.449秒ReadTimeout，未产生结果；单独保留，不混入主表。
总计本轮20次真实请求（18主对照+2追加），没有重跑丢弃失败以挑选成绩，无建单，费用未知。

追加没有复现32768截断，不能保证65536一定足够；也不能从173秒对238秒得出提高上限使模型更快，
输出本身具有随机性。未隐藏任何高推理原文，只是不保存/发布模型隐藏推理内容。

建议：继续保持相同model，但把Reviewer模式和额度配置显式管理。局部任务none可作为实验默认；
完整复杂审查目前所有模式都不可靠，应先解决输出分类矛盾/伪造引用，或简化输出契约。
不建议默认高推理或无限加额度，也不能仅因none快就宣称质量达标。生成Agent的max_tokens现真实生效，
若发现reasoning占满2048而无工具输出，应有依据地提高LLM_MAX_OUTPUT_TOKENS或明确其effort，不能回到失效参数。
