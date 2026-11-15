# 当前检索实现

## 数据契约

data/facts/helpdesk.jsonl 是唯一事实源，共 12 条合成事实。每条包含稳定 fact_id/source_id、产品、系统/客户端适用条件、发布日期、状态和模拟标记。E102、E201、A401 都只具有合成数据定义的含义。

本阶段一条短事实生成一个完整章节 chunk，保留标题、适用条件和正文；无需对短资料机械 overlap。尚未实现长文档解析与 token 分块。chunk 保存 parent_id、fact_ids、splitter_version 与内容 hash。build-index 同时生成图谱和 sidecar，从同一事实源恢复来源与版本。

## 一次查询

retrieve-debug E102 --os-name "Windows 11" --client-version "2.0"：

1. 验证事实源 hash 与当前 encoder 配置；不兼容即要求重建。
2. 保留 query 原文，用确定性实体链接器生成 Adapt schema 3.0 计划。该能力没有宣称是模型规划；传入非法计划时标记 vector-only 降级。
3. Adapt 图谱检索命中 E102；适用性过滤保留 Windows 11 / 2.0 的边，排除 macOS、1.0 和撤回内容。
4. 向量通道使用原始 query。针对当前小数据集穷举候选，过滤适用性后取 Top-K，避免少量候选过滤为空。Fake Encoder 只测试数据流。
5. 保留 Adapt 路内去重与配额/排名排序；未实现同一候选跨路贡献累加，不称完整标准 RRF。
6. sidecar 恢复图谱的 fact_ids、来源、条件与 mock 标记。最终按 limit 截取证据并重新装配 context，使二者一致。

图边和文档目前可包含同一事实，并未跨路消重；客户端应按 fact_ids 计算事实覆盖。共享手册统一可读，没有把私有历史工单导入知识库。

## 已知限制

没有真实语义指标，没有经过标定的无答案阈值。近邻返回不代表有正确答案；当前明确披露该限制。没有模型检索规划器、多轮改写、BM25、reranker 或 claim 级支持核验。最终答复仅检查引用 ID 是否来自当次检索，不能证明建议与证据一致。

构建在新候选目录完成并校验后原子切换 current-index.json，失败不替换现有索引，旧目录保留。每个 KnowledgeService 实例固定一个目录。修改事实源后旧实例拒绝查询并要求重建；没有在线热重载的完整运维协议。
