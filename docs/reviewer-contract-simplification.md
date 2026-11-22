# Reviewer契约简化与成对错误回归

更新：2026-11-22。本轮在保留完整业务单元一次性交付的前提下，将审查模型输出与程序最终路由分离。

## 改动

Reviewer不再填写verdict、severity或真实长证据ID。模型只输出最多5条ReviewFinding：

- `category=blocking`：程序路由为revise；必须有claim_ref、evidence_refs、conflict_span_refs、具体reason和impact。
- `category=context_needed`：程序路由为clarify；说明缺什么事实及理由。
- `category=suggestion`：程序路由为approve，作为非阻断建议保留，不强制返工。

程序按category计算结论，避免模型同时填写issues和verdict产生自相矛盾。短别名由程序生成：`C0/C1`表示候选主张，`E1`表示证据，`P1`表示程序解析的原文段落。程序再映射回真实ID和原文，拒绝不存在的别名、跨证据段落或无影响说明。

这不是简单把所有warning放行：关键事实/动作冲突仍要求blocking；仅可选措辞/排版/不影响当前回答的补充才是suggestion。当前完整业务单元仍全部发送给Reviewer，未做片段裁剪。

## 成对回归

新增 `data/evaluation/reviewer-pairs.jsonl`：两个成对问题各一条正确候选和一条只改动作的错误候选，固定用户范围为judgment/next_step，不要求完整流程。
计划以相同模型、同一资料和三次重复比较错误拦截、正确误拒、结构有效和审查调用。评测脚本支持 `--cases`与`--repeat`。

本轮真实一次运行因输出契约/服务结果产生2个review_errors，未声称准确率提升；后续重跑需先核对无效输出原因再统计。离线契约测试覆盖category路由、别名映射、关键问题和完整证据仍交付。

## 边界

完整材料的大输入、模型推理/输出上限、provider抖动和审查误拒未因契约简化自动解决。`claim_ref`只是程序别名，不是模型事实证明；模型仍可能把真实冲突归错category，人工样本仍需核验。原来的Reviewer七题和新成对数据均不是生产准确率基准。


2026-11-22：[逐项Reviewer与短中长可靠性对照](reviewer-reliability.md)已接入。
当前wire改为每个C项的supported/conflict/uncertain检查，仅提交P编号，由程序推导证据与结论；
完整材料保持一次性交付。旧finding-only模式保留作冻结基线，在线使用checks。
