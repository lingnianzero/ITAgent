# 检索检查集

`retrieval.jsonl` 是开发者独立手写的 12 个口语问题，没有从程序生成的 search.questions 复制。
人工按业务范围标注可接受的业务单元 ID；同单元多个块不重复计算命中。
其中 dev/holdout 各 6 题，holdout 用作本轮保留检查，后续不要用它反复调参。
这些是已阅读合成手册的开发者写的问题，不是盲测或真实用户分布。

本轮只评向量排序：Top 10 个合法块按首次出现顺序去重为业务单元，计算 Hit@1、Hit@3、MRR。
多个 expected_flow_ids 是等价可接受答案，命中任意一个即可，不能把 Hit@K 称为多证据 Recall@K。
过滤检查要求零跨系统/版本/产品及撤回资料；不推断用户未提供的条件。
验收门槛为两组各自 Hit@3 ≥ 0.8 且范围违规为零；小样本达标不代表生产质量。

未知问题拒答、答案支持性、图谱收益、多轮任务和完整流程装配不在本检查范围内。
Fake 模式仅允许显式 `--allow-fake` 检查脚本契约，结果永远为 contract_only。


## 不提供产品类别的对照评测

```bash
.venv/bin/helpdesk retrieval-eval --without-product --report var/retrieval-mixed-evaluation.json
```

此模式从每题过滤条件中移除 product，仅保留原有系统与版本，不从标签或模型推断产品后再过滤。
同一进程/索引/模型同时执行原过滤条件对照，记录 provided_filter_rank、rank_change（正数表示退步）、
lost_hit_at_3、实际 filters 和 provided_filters。原问题集不改写。
expected_products 仅由正确业务单元元数据生成评测标签，不传入检索器。
Top-1产品匹配率表示首个结果的产品类别与标签一致，不表示实现了分类器。
other_product_units_at_3 按前3个业务单元计数，跨题累加；其他类别候选是噪声观察值，
并非权限或适用条件违规，也不证明其在所有上下文中都不相关。

除原有门槛外，无产品模式要求每组首位产品匹配率≥0.8，且相比提供产品过滤不丢失Top-3命中。
延迟仅统计无产品过滤的向量检索，不含对照检索；编码调用统计包含两组检索。
该集合已用于历史优化，本轮只作为固定回归集，不能称为新盲测。
实际MCP另检查最终证据装配（limit=10）；向量排名与最终返回证据须分别验证。

## 操作型候选审查集

reviewer.jsonl包含7条开发者编写的固定候选：2条预期可接受，5条故意错误。
`helpdesk reviewer-eval`会以真实模型逐条审查并产生费用；默认不在离线测试中调用。
expected标签仅由评测器评分，审查请求不包含标签。它不是原检索12题的保留集，
也不是完整Agent任务成功率测试；正例标签仍需人工核查其适用条件和信息完整性。
本轮全部被拒，结果和误拒争议原样保留，见docs/reviewer-verification.json。


## Reviewer短中长逐项可靠性集

`reviewer-reliability.jsonl`为12个手写诊断情景：短/中/长各4题，实际交付完整原文1/3/13块。
覆盖支持、明确冲突、条件未知，并保留三组单动作变化的正确/错误对照。
`reviewer-baseline-contract.json`为本轮改动前冻结的system提示及wire schema，配合保留的旧resolver做基线。
`reviewer-reliability`命令前后使用同一模型/none/4096预算，每轮24次付费请求，默认2轮48次。
期望标签/rationale只用于评分，不进入模型请求。不是独立保留集或生产任务成功率基准。
v1诊断的3个未知标签语义不符已记录，修正候选后全量重跑，旧结果仍保留；见docs/reviewer-reliability.md。
当前unknown以底层事实未确定为标准，而模型会将未经确认的肯定答案判conflict，两者需人工核对，不静默改标签。
