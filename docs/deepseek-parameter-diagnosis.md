# DeepSeek输出与推理参数排查（2026-11-22）

不更换模型，不修改应用或.env。当前服务api.deepseek.com、模型deepseek-flash。
核对官方文档：

- https://api-docs.deepseek.com/api/create-chat-completion
- https://api-docs.deepseek.com/guides/thinking_mode

文档声明使用max_tokens，未列max_completion_tokens；未指定thinking或reasoning_effort时默认启用thinking且effort为high。
项目目前使用ChatOpenAI.max_completion_tokens，且没有明确thinking，可能导致输出上限未生效并默认长推理。
已安装LangChain的_get_request_payload还会把普通max_tokens重命名为max_completion_tokens，因此不能仅改构造参数名。

## 真实对照（5次请求）

| 输入/配置 | 耗时 | 生成token | 推理token | 结果 |
|---|---:|---:|---:|---|
| 简短输出压力测试，max_tokens=64，thinking disabled | 1.135秒 | 64 | 未报告 | finish_reason=length |
| 相同压力测试，max_tokens=64，thinking enabled/low | 1.090秒 | 64 | 64 | finish_reason=length，无最终答案 |
| 原完整冻结审查，max_tokens=2048，thinking disabled | 7.287秒 | 726 | 未报告 | 工具结果到达，ReviewDecision校验失败 |
| 原完整冻结审查，max_tokens=2048，thinking enabled/low | 16.359秒 | 2048 | 2048 | finish_reason=length，未生成有效审查工具结果 |
| 完整审查disabled重复一次 | 6.039秒 | 630 | 未报告 | revise，结构校验通过 |

64/2048处精确截断说明本轮max_tokens参数被服务执行；相比此前max_completion_tokens=2048却报告两万多个token，长度控制问题得到定位。
未单独只改max_tokens保留默认high，以避免再次触发大量推理；因此延迟改善不能分别归因于参数名或关闭thinking。
关闭thinking的两次均在约6～7秒返回，比历史完整材料110～180秒短，但单次采样、缓存与模式同时变化，不是正式性能基准。
一次无效审查、一次有效审查，不能据此证明审查准确率提高。

## 同模型建议

保留主Agent与Reviewer相同model字段。Reviewer单独覆盖请求参数：

```python
# 省略普通max_tokens/max_completion_tokens，避免SDK重命名。
ChatOpenAI(
    model=原模型名称,
    extra_body={"max_tokens": 2048, "thinking": {"type": "disabled"}},
    # 其余连接/重试/超时沿用
)
```

这段仅说明参数方向，未修改运行配置。序列化检查确认extra_body保留max_tokens/thinking且不产生顶层max_completion_tokens；后续落地仍应使用实际SDK HTTP契约测试确认最终请求体合并。

主Agent可以继续使用同模型的推理模式，Reviewer先用non-thinking验证；若质量不足再比较low+更合理的总token上限。
max_tokens在推理模式包含推理和最终输出，本轮low在2048以内全部用于思考而无最终结果，盲目降低上限会导致不可用。
修复长度参数是前提，不意味着要无条件保留主Agent此前未受控的高推理与长输出。

后续应独立配置provider参数风格、生成/审查的thinking与token限制；其他OpenAI兼容服务不应被强行套用DeepSeek参数。
继续保持程序硬校验、审查问题分类和失败回退；另验证相同错误/正例候选的漏检、误拒和时延，再决定Reviewer默认模式。

本轮API请求5次，无建单、未改代码/模型/.env，费用未知。原始记录var/deepseek-parameter-*.json，脱敏结果见deepseek-parameter-diagnosis.json。


2026-11-22：[同模型Reviewer参数适配与推理模式对照](reviewer-model-options.md)已实现，
官方DeepSeek使用max_tokens，Reviewer默认4096/none，生成与审查保持相同model。
