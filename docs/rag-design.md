# 当前检索实现

## 输入：独立的完整手册和关系源

语料源为 data/corpus/manuals/ 下的 Markdown 文件（16 份：12 份短说明、4 份长手册）；图谱仍独立读取 data/graph/relations.jsonl 的 10 条服务目录关系，不从手册复制事实。标题和正文直接由程序解析，源文件不再保存 JSON sections/flows/search。

## 标题约定与自动业务单元

manual_parser.py 约定 H1 是文档，H2 是完整业务单元，H3+ 是内部检查、步骤、分支和说明。父子关系来自原文标题顺序和层级，不由模型提取或人工另填成员列表。可选标题锚点只用于稳定 ID，无锚点按标题计算。手册必须具有一个 H1、至少一个非空 H2，标题不可跳级；围栏代码中的伪标题忽略，重复单元编号/未闭合代码/未知前缀属性明确失败。

文档与业务单元开头的可读引用属性（产品、系统、版本、有效状态等）用于范围校验；文档公共前言、前置条件与注意事项继承到全部业务子块。单元不能扩大特定父系统/版本范围，撤回资料不会重新启用。未知条件保留为空，不能从正文猜测。完整格式见 data/corpus/README.md。

程序从 H2 生成内部 Section 和 BusinessFlow，每个 H2 的全部后代块属于同一流程；H3 不成为新业务流程。结构解析结果进入 business-units.json，包含 flow_id、title、parent_id、section_ids、evidence_ids、derived_by=heading_hierarchy、source_heading_line 和 scope。该文件用于检查派生结果，不需手写，也不是额外事实来源。

## 检索表示、分块及来源

每块的 retrieval_text 由文档标题、章节路径、系统/版本/状态、继承的前提与安全限制，以及该块完整正文组成。不再把标题生成的摘要、模板问题和关键词作为向量输入；这些旧 search 字段仍接受 schema 校验并保存在 payload，以保持输入契约。content 保留可引用正文、出处及分段提示，metadata 保存索引诊断，二者与检索文本分别管理。

第一阶段保持原来的 Markdown 结构/字符分块（1000字符软目标、6000字符原子上限）。BGE-small 构建时再用同一模型的实际 tokenizer 检查完整编码输入，包含特殊 token，限额为配置的 max_length（默认512）。仅对超限原块继续按标题、段落、整行步骤和句子细分；无自然边界的长句最后按字符范围细分并重新计数。新块保留章节路径、原步骤编号和业务单元归属；同一步骤续段显式标记，不重新编号。表格跨行拆分重复表头；单行表格、围栏代码或继承背景本身无法安全容纳时明确拒绝构建，要求调整源结构，不截断原文。

原分块同源关系记录在 original_piece_id/original_piece_lines，token_part_index/count 描述细分顺序；embedding_tokens/max_tokens 记录真实预算。source_lines 仍定位源行，句内续段可以共享同一源行；表格子块的源行定位数据行，重复表头可回到 original_piece_lines 定位。细分后统一重算前后块和 flow_evidence_ids，因此业务单元范围保持不变。Fake 后端无真实 tokenizer，只用于契约测试，不报告经过 token 预算验收。BGE-small 文档编码器遇到超限输入会直接失败，查询输入仍可截断并统计。

2026-11-18 的真实构建将原42块中的3块细分为13块，总计52块，另外39块ID保持；最长输入498 token，零文档截断。加入正文的同时还加入继承的安全条件，因此超限数量与此前只统计“正文＋标题”的1块不同。流程补取仍按完整业务单元装配，并受原有证据条数和字符预算约束；块数增多可能使默认limit更容易不足，必须保留缺口提示。

metadata 保存实际源文件行号 source_lines、source_location，H2 所在 source_heading_line，以及相对单元正文的 section_lines。引用仍有源文档/单元/行范围定位。长块保留 parent_id、section_id、heading_path、fact_ids、前后块 ID、flow_id 和 flow_evidence_ids。flow_grouping=heading_hierarchy 明确分组来源。metadata/payload 不复制全文或其他平台章节。

手册文件名派生文档编号；可选标题锚点保持单元 ID 稳定，未加锚点时改标题会改变 ID。源文档中的每个 H2 对应一个事实组，分出的重复块不能重复计事实 Recall。当前完整性是对约定标题范围的覆盖，无法发现作者漏写或隐藏在别处的语义依赖。

## 构建与兼容性

source_hashes.corpus 汇总所有 .md 相对路径及内容哈希，新增、删除、重命名和正文改动都会失效；graph、domain 独立记录哈希。业务解析规则 parser_version=markdown-business-units-v1、文字模板 manual-body-content-v6、切分规则 markdown-sections-token-v2 与参数均纳入兼容性检查。

build-index 全量生成 chunks.jsonl、business-units.json、graph.tsv/sidecar.json 和 Adapt vector/ 三文件。corpus_count 是输入文件数，chunk_count 是实际向量记录数，graph_count 是独立关系条数。旧版 JSONL 流程清单和旧索引不再作为默认入口，必须重建。候选目录加载校验成功才原子切换 current-index.json；失败不替换旧指针，不改工单数据库。运行中的知识 MCP 服务应重启加载新版本。

## 命中子块后调取完整流程

evidence.py 按程序从 H2 派生的 flow_evidence_ids 取回同索引原文：核验同文档/单元/产品/系统/版本且 active，再按原文顺序装配，去重。补取不新增模型或 embedding 请求。图谱不参加手册补取，related_sections 或其他 H2 不会无条件扩展。

保留原 evidence_id/source，成员补取得分为 null，metadata 标记 retrieval_method=flow_expansion、expanded_from。默认每单元最多12块/6500字符，同时服从查询 limit（包括补取成员，最大10）和总上下文10000字符。预算足够时可恢复完整H2流程；否则返回合法部分，列出缺失块、原因和中文不完整提示。不截断原文步骤以强行标记完整。

flows.complete=true 仅表示当前拿齐标题约定范围，不能证明现实业务规则正确或任务已完成。缺原文、撤回、范围冲突、数量/字符预算不足会明确返回 missing_evidence_ids 和 reasons。极端预算下无法展示任何块，也会保留结构化缺口。每块 flow_status 和最终 context/diagnostics 保持一致。

## 验证与限制

```bash
uv run helpdesk build-index
uv run helpdesk inspect-chunks --parent-id handbook-vpn-2026 --limit 20
uv run helpdesk retrieve-debug E102 --os-name "Windows 11" --client-version "2.0" --limit 10
```

当前只接收明确标记的合成手册，尚未验证生产资料接入。默认 Fake Encoder 无真实语义，精确搜索文本的测试不能说明自然语言召回质量。真实 BGE-small CPU 的正文检索与编码 token 预算已实测，结果见 retrieval-body-baseline.json。模型检索规划、父文档多样性重排、BM25/reranker、无答案阈值和引用支持核验仍待实现或验证。

没有自动语义理解流程依赖；文档编写约定要求作者把完整业务放入同一H2。必要信息散落在其他H2或外部链接时，应调整文档/人工确认，而非默认为已经补齐。当前也不支持任意HTML/PDF/Setext标题或未标注的平台条件，遇到不符合约定的结构明确失败或说明限制。


## 不预先指定产品类别

查询 filters 中的 product 本来就是可选项；未提供时，在所有 active 产品资料中共同检索，
仍执行用户明确提供的系统/版本条件。本轮保持检索算法不变，不添加类别识别或硬路由。
新增 `retrieval-eval --without-product`，同索引对照原产品过滤排名，并报告跨类别候选。
2026-11-18 的12题固定回归中，正确单元排名均未退步，Top-1产品匹配12/12；
开发/保留集Top-3均6/6。前三业务单元合计6条其他产品候选，未挤掉正确Top-3结果。
真实stdio MCP以无product条件查询12题，limit=10时均返回至少一条标注的正确单元原文证据，
系统/版本/有效性违规0。没有验证所有单元都完整，也没有验证缺失系统/版本时自动澄清。
逐题结果见 retrieval-mixed-baseline.json，边界见 data/evaluation/README.md。
