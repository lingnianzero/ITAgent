# 验证记录

环境：2026-11-15，WSL2 Linux，Python 3.12.3；依赖精确版本见 uv.lock。

## 项目测试

命令：`bash scripts/verify.sh`，其中包含：

- `ruff check .` / `ruff format --check .`：检查项目代码；排除 vendor 与环境目录。
- `pytest -q`：业务事务/幂等并发、用户隔离、版本竞争、原子索引发布、版本过滤、上下文、授权篡改、trace 脱敏、模型预算与模拟 HTTP SDK 协议。
- `python -m unittest discover -s vendor/adapt/tests -t vendor/adapt -q`：Adapt 原回归。

最终运行结果见下方追加记录。

## 恢复测试的实际边界

恢复测试从独立 CLI 进程启动执行，使用实际 stdio MCP 子进程和临时 SQLite 文件：

1. after-prepare：持久化授权意图后，派发前执行器 os._exit，重启 CLI 后建单成功。
2. after-commit：业务 MCP 提交工单+账本后 os._exit，响应丢失；应用保存 unknown。新执行器重试复用原键，返回同一工单。
3. after-result：执行器收到工具结果、保存动作成功和后续 checkpoint 之前 os._exit；新执行器恢复，数据库中仍只一张工单。
4. 另测完成后显式重放原任务，动作标识和工单编号不变。

断言检查工单条数、operation_id、idempotency_key、动作状态及恢复返回编号。不是仅模拟异常或对象重建。

## CLI 冒烟

seed-demo、build-index、mcp-smoke 已实际执行，发现 6 个 MCP 工具，设备/服务状态/知识查询成功。默认使用 12 条合成事实和 Fake Encoder。

llm-smoke 已实际执行，缺配置时返回 pending、退出码 2；没有发出外部模型请求。模拟 HTTP 测试只验证已安装适配器契约，不证明真实 provider 或模型能力。真实 BGE 测试跳过，未进行真实语义评测。

## 实施中发现并修复

- Adapt 初次快照缺旧测试引用的 export/tomato_triples.tsv：补齐来源与摘要后，81 项回归中 80 通过、1 个真实 BGE 测试跳过。
- 模拟协议测试暴露配置赋值绕过 SecretStr：启用配置 assignment 校验后，通过该测试。
- Ruff 初次全目录扫描覆盖了 .venv：改为 extend-exclude 保留默认环境排除；未对依赖源码执行自动修复。
- 图谱证据恢复来源后，重新按最终 evidence 列表装配 context，防止 limit 与上下文不一致。

## 最终统一验证结果

`bash scripts/verify.sh` 退出码 0：Ruff 检查通过，26 个文件格式检查通过；项目测试 **31 passed**；Adapt **Ran 81 tests, OK (skipped=1)**。项目测试全部使用离线/模拟模型，无真实模型费用。

## 工具环境整理后的回归（2026-11-15）

将 uv、uvx、GitHub CLI 迁移到 ~/.local/bin，逐个核对迁移前后文件 SHA-256 一致后删除临时 .bootstrap。GitHub 凭据助手路径同步更新；项目依赖仍由 .venv 管理。

`uv run --no-sync helpdesk doctor` 显示 `uv_on_path: true`、`project_environment: true`，没有虚拟环境不匹配警告。`bash scripts/verify.sh` 退出码 0：Ruff 检查通过，27 个文件格式检查通过，项目 **31 passed**，Adapt **81 项中 80 通过、1 跳过**。旧交互终端若仍激活 .bootstrap，须自行执行 deactivate 和 hash -r。

## 数据库初始化重构回归（2026-11-15）

新增 init-db，保留 seed-demo 兼容别名。数据库初始化不再通过创建不同用户的服务对象触发；应用入口显式初始化。新增测试验证服务对象构造不创建数据库、初始化五张空表、重复执行两个命令均保留已有工单与事件。

Ruff 检查和格式检查通过。受限沙箱内 MCP 初始化出现超时；在与之前验收一致的正常执行环境重跑，项目测试 **33 passed in 28.91s**，覆盖真实 MCP 和故障恢复。未修改 Adapt 算法或依赖，未调用外部模型。

## 独立语料与图谱来源回归（2026-11-16）

语料迁移到 data/corpus/manuals.jsonl（12 条），独立服务目录关系位于 data/graph/relations.jsonl（10 条）。图谱不再从手册复制事实；两个构建函数分别生成文字记录和关系图谱。旧索引按 build_schema 明确拒绝，需重新 build-index；本地当前索引已重建。

`bash scripts/verify.sh` 退出码 0：Ruff 检查通过、28 个文件格式检查通过；项目 **44 passed in 33.10s**；Adapt **Ran 81 tests, OK (skipped=1)**。

新增/调整测试覆盖：两路独立来源与互补内容、图谱独有关系不进入向量集合、同一查询获取手册步骤及组件信息、两跳路径保留与全边适用性过滤、无图谱匹配仍检索语料、单独修改任一来源不改变另一种产物、语料/图谱/领域配置分别使旧索引失效、非法关系源构建失败不切换当前索引。

旧测试曾依赖图谱也包含手册步骤；分离后改为分别检查图谱版本条件和向量候选过滤。互补查询使用完整手册文本作为确定性输入，Fake 排序通过不表示自然语言语义质量。所有新测试均使用 Fake Encoder，没有进行真实模型或真实 embedding 实验。

## 检索描述与完整正文分离回归（2026-11-16）

重构全部 12 条语料：新增 search.summary/questions/keywords，text 扩展为包含适用场景、操作步骤、升级条件及注意事项的章节；编译时分别生成 retrieval_text 与 content，并保留系统、版本、错误码、状态等共同条件。图谱文件保持不变。

`bash scripts/verify.sh` 退出码 0：Ruff 检查通过、28 个文件格式检查通过；项目 **52 passed in 31.14s**；Adapt **81 项中 80 通过、1 个真实 BGE 测试跳过**。

新增测试通过实际 Adapt 构建/加载对比向量矩阵，确认编码输入是 retrieval_text；使用完整搜索描述作为确定性查询，确认返回的是完整 content 且不把 search 提问塞入引用上下文。另覆盖仅修改检索提问时正文不变、独立哈希变化、非法 search 字段拒绝发布和旧模板必须重建。

已实际运行 build-index，当前索引中 12 条 chunks/向量记录均满足 retrieval_text != content，向量矩阵仍为默认 Fake 的 12×8。仅确认工程契约，没有评估自然语言语义相关性，也不宣称本次分离带来质量提升。var/索引文件与字段说明.md 已同步补充 search 和模板/文本指纹字段。

## 长语料与 Markdown 分块回归（2026-11-16）

新增四份多章节合成手册：VPN、企业账号、软件安装与工单交接，共 19 个显式章节；加上原有 12 份短资料，总计 16 份输入。独立图谱仍为 10 条关系。具体覆盖范围和未覆盖项见 data-coverage.md，不能将资料覆盖视为模型任务成功率。

新增 ingestion.py：Pydantic 文档/章节校验、明确的范围继承、标题/段落打包、表格/连续步骤/代码围栏原子保留、超限拒绝、父标题说明继承、局部搜索描述和段内来源行。长文 metadata/payload 不再复制全文；共同安全限制在所有子块中保留。新增 inspect-chunks CLI，按父文档查看块。清单记录 chunk_count、chunk_policy、splitter_version 与新模板版本。

`bash scripts/verify.sh` 退出码 0：Ruff 检查通过、32 个文件格式检查通过；项目 **70 passed in 31.19s**；Adapt **Ran 81 tests, OK (skipped=1)**。新增/调整断言覆盖：短 FAQ 不拆、长章拆分、条件/安全限制继承、撤回父子规则、关联章节检查、同章局部编码不同、表格/步骤/围栏完整、代码中的伪标题、前言和父标题语境、无关章节插入不重命名、重复内容 ID 唯一、超大原子块/上下文/搜索描述明确失败、完整块上下文预算与诊断一致、旧切分策略拒绝加载和检查 CLI。

已实际运行 build-index，生成 **36 块**：12 个短资料块、VPN 手册 11 块、账号 5 块、软件 5 块、交接 3 块。Windows 11 / 2.0 长章分为 6 块，仍各自携带版本与安全限制；图谱输入 hash 不变。所有块保持 retrieval_text 与 content 不同，当前矩阵为 Fake 36×8。没有真实 embedding/模型质量实验；没有用这批 search.questions 宣称独立评测效果。

## 业务流程分组与受控补取回归（2026-11-16）

新增 BusinessFlow/Manual.flows 和块级 flow_id/title/section_ids/evidence_ids/grouping。原有长手册按明确流程分组，其中工单交接将记录、授权写入、证据复核三个同范围章节组成一个完整单元；未声明流程的章节默认自成组。章节内容与图谱来源保持独立。模板升级为 manual-search-content-v4，本地已重新 build-index，仍为 16 份资料、36 块、10 条关系。

新增 evidence.py：从当次命中块补取同一索引中声明的流程原文，逐成员核对所属文档/流程/产品/系统/版本/状态与用户过滤。补取受工具 limit（包含补取条数）、单流程 12 块/6500 字符、全局 10000 字符约束。缺少原文、成员撤回或范围不符都列明缺失 ID 与原因，部分结果明确提示不能当作完整方案；无条件扩展 related_sections 或跨平台父文档未实现。每个补取块使用原 evidence_id/source，score=null，保留触发关系，不伪造相关性分数。

`bash scripts/verify.sh` 退出码 0：Ruff 检查通过、34 个文件格式检查通过；项目 **95 passed in 29.38s**；Adapt **Ran 81 tests, OK (skipped=1)**。新增 25 个流程补取相关测试覆盖完整有序恢复、同流程去重、四类预算不足、六种范围/状态拒绝、缺失成员、极小预算、显式跨章流程、非法分组、短 FAQ/图谱分离、用户过滤、防止损坏索引对象及 Fake ask 缺口展示。

其中一项新增测试最初误引用不在当前长手册夹具中的短资料，导致 StopIteration；已改为该手册确有的独立章节，单项集 25 项及全套 95 项均通过。

实际查询仅精确命中 Windows 2.0 的“登记与连接”子块：limit=10 时补齐 6/6 块，包含现场确认、步骤、分支表和复核，context 为 7137 字符；limit=2 时图谱占一项，原文返回 1/6 块，明确缺失 5 块，原因 evidence_limit。complete 只表示声明成员已全部获取，不表示资料真实性、流程执行完成或用户问题解决。Fake 精确输入不是自然语言语义质量实验。

## 原始 Markdown 标题派生业务单元回归（2026-11-16）

将16份源资料迁移为 data/corpus/manuals/*.md，移除旧 manuals.jsonl；不再要求源文件包含 sections/flows/search JSON。按约定 H1 是文档、H2 是完整业务单元、H3+ 是内部结构；程序自动生成流程成员和结构搜索描述。交接手册将原三章放入同一H2，内部标题保留，自动归为单个流程。标题锚点仅可选稳定ID，不是依赖清单。

新增 manual_parser.py、parser_version=markdown-business-units-v1、语料模板manual-search-content-v5。构建新增 business-units.json，展示自动派生单元、原H2行号和成员ID。语料指纹汇总 .md 的相对路径与内容，覆盖增加/删除/重命名/修改。每块记录源文件真实行号，公共前言和明确条件继承；旧索引必须重建。

`bash scripts/verify.sh` 退出码0：Ruff检查通过、52个文件格式检查通过；项目 **111 passed in 29.54s**；Adapt **Ran 81 tests, OK (skipped=1)**。新增16项解析测试验证：只给手册即可派生流程、各平台范围隔离、真实行号对齐、围栏内伪标题忽略、引用行位置、标题锚点可选和稳定性、非法结构/属性拒绝、目录变动使索引失效、无人工流程声明的构建→检索→完整补取端到端、失败构建不替换原指针。已有JSON阶段夹具按实际Markdown来源和派生字段调整，内部契约校验仍保留。

实际重建结果：16份资料、29个H2业务单元、42个向量块、10条独立图谱关系。仅命中Windows E102“登记与连接”，limit=10时恢复6/6原文块，context为8330字符。这里只验证标题约定下原文覆盖与流程补取，不证明原说明书业务语义正确，也未调用真实模型/encoder评估自然语言质量。

## 开发进度报告与提交前复核（2026-11-16）

根目录新增《当前开发进度报告.md》，汇总已实现、待验证、计划与风险。再次执行bash scripts/verify.sh：Ruff检查及53个文件格式检查通过；项目111 passed in 29.43s；Adapt Ran 81 tests, OK (skipped=1)。待提交源码和文档的常见密钥模式扫描未发现命中，var/.env/.venv保持忽略。未请求真实模型。


## 2026-11-17：真实 BGE-small CPU 验收

网络恢复后，执行锁定的 `embedding` 可选依赖安装，下载
`BAAI/bge-small-zh-v1.5` 的固定提交 `7999e1d3359715c523056ef9478215996d62a620`。
实际运行 PyTorch 2.7.1+cpu / Transformers 4.51.3，模型使用 CPU FP32、batch 1、2 线程。

- 完成 42 × 512 索引重建，42 份编码输入无截断，构建 13.236 秒。
- `helpdesk retrieval-eval`：开发集 Top-3 命中 5/6、保留集 6/6，范围违规 0；
  已记录 `dev-license` 正确单元排第4的失败，未按保留集调参。
- `helpdesk mcp-smoke` 通过；另经真实 stdio MCP 查询确认返回真实 encoder 标识，
  Windows 11 / 2.0 E102 流程在 limit=10 下完整补取 6/6 块。
- 显式设置 `ITAGENT_TEST_EMBEDDING_MODEL` 后运行 `bash scripts/verify.sh`：
  Ruff 与格式检查通过，项目 **123 passed in 45.99s**；Adapt **81项中80通过、1跳过**。
  跳过项是 vendor 的 BGE-M3 测试，不是本次 BGE-small 验收测试。
- 本次真实模型测试还验证 CPU 设备、512维 float32 单位向量、生成器输入、超长文本截断、
  空输入与错误输入处理，以及 max_length 改变后拒绝复用旧索引。

版本化结果见 [retrieval-baseline.json](retrieval-baseline.json)，包括问题集、知识源和模型内容哈希。
这些结果只证明本轮小样本向量检索和接入链路；真实生成模型、未知问题拒答、答案支持性、
双路收益和负载性能均未由本次验收覆盖。


## 2026-11-18：正文编码与 token 细分回归

- `build-index`：真实 BGE-small 编码52块，最长498 token，文档截断0，构建11.441秒。
- 固定12题同模型/知识源/问题集对照：许可证正确单元4→2；开发集Top-3 5/6→6/6，
  Hit@1保持5/6，固定保留集Hit@1/3保持6/6，范围违规0。两份版本化报告均保留。
- 真实 stdio MCP 查询许可证问题（limit=10）成功返回许可证单元完整3/3块，包含“提示数量不足”原文。
- 显式启用本地真实模型运行 `scripts/verify.sh`：Ruff/格式通过，**129 passed in 46.22s**；
  Adapt 81项中80通过、1跳过（BGE-M3）。
- 新测试覆盖完整正文实际参与向量、模板问题变化不改变正文向量输入、token限额、
  原编号和句内续段、源行、表头重复、超长代码/表格行/背景明确拒绝，既有恢复/过滤/补取回归通过。

两项旧断言随新契约调整：短块现在必须编码正文；模板生成问题不再影响编码文本。
测试仍核验实际存储向量与 retrieval_text 编码一致、原文证据与引用不变，没有删除验证。
这是已查看过的固定小样本回归，不证明生产质量，也未分离正文表示和细分各自的贡献。


## 2026-11-18：混合产品语料，无产品过滤

- 执行 `helpdesk retrieval-eval --without-product --report var/retrieval-mixed-evaluation.json`，
  同一索引/模型/问题集运行无product与原过滤对照；只移除product，系统/版本保持。
- 开发集Top-1 5/6、Top-3 6/6、MRR 0.9167；固定保留集Top-1/3均6/6、MRR 1.0。
  所有12题正确单元排名与对照相同，lost_hits_at_3=0，首位产品匹配12/12。
- 前3个业务单元候选累计6条其他产品记录（开发2、固定保留4）；未影响当前Top-3命中。
  未提供product时其他类别候选不算范围违规；本次系统/版本/有效性违规0。
- 实际stdio MCP逐题不传product、limit=10：12/12返回正确单元原文证据，范围违规0。
  该检查只要求出现正确单元，不声称所有返回业务流程完整。
- 显式启用真实本地模型运行 `scripts/verify.sh`：Ruff/格式通过，**131 passed in 50.54s**；
  Adapt 80通过、1跳过（BGE-M3）。
- 新契约测试确认移除product且保留系统/版本、原标签不用于过滤、对照条件不改写原文件、
  CLI写出报告以及Fake只能标记contract_only；真实模型验收增加无产品模式。

结果见 [retrieval-mixed-baseline.json](retrieval-mixed-baseline.json)。当前无需改变检索算法；
这是固定小样本回归，不证明自动分类、环境抽取、澄清、未知拒答或实际问答效果。


## 2026-11-18：GitHub发布前复验

显式指定已下载的本地BGE-small模型后执行 scripts/verify.sh：Ruff及格式通过，
项目 **131 passed in 49.07s**；Adapt **81项中80通过、1跳过**。
本轮复验未重新发起付费生成模型请求；真实模型结果沿用本日13次请求的检查记录。
发布前检查未发现纳入版本管理的文件包含当前配置的API Key；本地密钥、运行数据及编辑器代理配置保持忽略。


## 2026-11-19：会话证据去重与累计覆盖

新增 tests/test_session_evidence.py 的8项测试，覆盖重叠/全重复结果、内容/来源/条件更新、
索引和未知版本边界、会话/reset隔离、同范围累计覆盖、不可用成员、成员清单变化、
限制过滤/无种子保守报告，以及live ask的实际ToolMessage路径和旧版本引用拒绝。
用可控模型回复驱动ask验证，没有发出付费LLM请求。

真实stdio MCP＋本地BGE-small的4次查询交付对照：软件许可证相同查询两次，
VPN E102 Windows 11/2.0以limit=5和10查询各一次。原始结果共103510字符，
去重/压缩后27582字符（-73.35%），14份新正文、10次重复引用。
第二次相同软件查询无新增正文；E102从2/6补至6/6后只交付新增4块正文。
提高limit是测试主动设置，不是定向续取；字符量下降不是provider token/费用测量。
版本化结果见session-evidence-verification.json，边界见session-evidence.md。

显式指定本地真实BGE-small运行 scripts/verify.sh：Ruff/格式通过，
**139 passed in 40.14s**；Adapt81项中80通过、1跳过（真实BGE-M3）。
未更改原检索评测集、索引、工具预算或付费模型配置；真实生成模型是否遵循新提示未作额外验收。


## 2026-11-19：搜索与业务单元读取解耦

- search_knowledge在线路径停止调用自动补取器，返回命中片段和版本化flow_entries；新增get_business_flow及flow-read CLI。
- tests/test_business_flows.py新增12项用例（含参数化）：搜索不补取、定向读取不编码、15块读取无块数限制、
  大小精确边界、索引/条件/状态/缺成员/归属/源变更失败、记录不变、会话去重与完整读取证明、
  MCP工具发现/读取/错误、流程提交拒绝后读取再提交、畸形读取不产生证明、CLI错误输出。
- 两项旧集成测试从“搜索自动完整补取”改为“搜索后显式读取并验证全部原文”，保留完整性/顺序/安全说明等断言。
  旧自动补取器的离线回归仍保留，不通过删除失败断言验收新行为。
- 真实BGE-small/stdio MCP：许可证3/3、Windows2.0登记6/6、网络调查7/7；重复读取0新正文。
  同一批搜索命中交给旧自动补取（limit=5），对应覆盖3/3、2/6、3/7；新工具不再争抢搜索名额。
  直接读取额外查询编码0次，结果保存在business-flow-verification.json。
- 12题无产品向量回归仍passed：开发Top-3 6/6、固定保留6/6，许可证第2，范围违规0。
- 真实模型小预算检查两次：一次5次请求预算耗尽；一次4次请求成功提交procedure，实际3次搜索+1次完整读取，
  引用登记6块原文。工具观察显示大写VPN过滤无命中，放宽后读取成功；已补充小写产品枚举说明，未修改过滤契约。
  本地记录var/flow-read-live*.json不入库，未执行建单，费用未核算。
- 最终显式启用本地真实BGE-small执行 scripts/verify.sh：Ruff/格式通过，
  **151 passed in 62.66s**；Adapt81项中80通过、1跳过（BGE-M3）。

当前保证仅对模型声明的procedure/procedure_flow_ids校验完整读取证明，不能自动识别所有自然语言流程承诺。
超大流程返回FLOW_TOO_LARGE，不支持分页；60000字符保护不是模型token保证。
本轮未改变向量、语料或图谱，不承诺LLM轮数/费用减少、答案事实支持性通过或任意长业务链完整。


## 2026-11-19：原文操作与查询结论校验

- 新增tests/test_answer_grounding.py的12项用例（含参数化），覆盖无来源许可证操作、
  有效原文搭配无依据前言、否定句局部截取、E102不存在断言、明确免责声明、
  空命中/查询失败/条件待确认的不同状态、缺步骤/引用/完整读取，以及提交错误后的修正循环。
- 操作型答案只渲染完整已读原文块；普通说明仅状态与已知不存在性表达检查，并非全句语义验证。
- 真实deepseek-flash三例分别3、4、4次请求；许可证澄清未再增加退出重新登录，
  E102在一次规则拒绝后完成条件澄清，操作例通过完整读取和4条逐字依据生成原文块答复。
  共11次真实请求，无建单；原始回复留在var/answer-grounding*.json，摘要见answer-grounding-verification.json。
- 最终显式启用真实本地BGE-small运行scripts/verify.sh：Ruff及格式通过，
  **163 passed in 58.02s**；Adapt81项中80通过/1跳过。
- 前两次真实检查后增加明确免责声明放行规则并加离线测试；未额外重复付费调用。
  新问题措辞强化了来源要求，小样本不是同提示受控对照，不能宣称幻觉已消除。


## 2026-11-19：按需Reviewer实验

新增tests/test_reviewer.py的13项用例（含参数化），验证只给审查者submit_review工具、
独立两条消息与完整原文、用户事实/模拟观察来源区分、approve/具体issue契约、未知引用拒绝、
审查通过放行情景化action、一次修订后通过、二次拒绝回退、格式/接口错误/预算不足回退、
关闭审查保留原文、普通澄清跳过审查、上下文超限不调用provider、取消传播、坏引用不进入审查。
旧测试fixture显式关闭Reviewer，持续作为原文基线；新增Reviewer测试显式开启，均不调用外部模型。

真实模型固定7候选：5个预设错误均revise，2个预期正例也revise，按预设标签5/7，
漏检0/5、误拒2/2，审查协议错误0；逐题结果保留，未调标签或重跑挑选成绩。
问题涉及无依据登录、否定反转、版本冲突、重复失败步骤、虚构执行及两个预期正例。
每次审查新增1次请求，实测耗时7.700～34.335秒，均值16.776秒，不是负载基准。
真实全链路另外6次请求，独立审查超时后回退原文，没有放行候选；本轮总计13次请求，无建单。
审查成功和有限修订链路通过可控模型测试，但真实稳定放行仍待验证。
见reviewer.md与reviewer-verification.json，不能把全拒绝当作消除幻觉的证明。

最终显式启用本地真实BGE-small运行scripts/verify.sh：**176 passed in 56.26s**；
Adapt81项中80通过/1跳过（BGE-M3）；Ruff及格式通过，未在回归脚本中额外调用付费生成模型。


## 2026-11-20：程序原文编号替代模型抄写

- 新增source_spans.py，按当前索引、证据ID、整块内容和局部行范围生成稳定编号；普通行、表格与代码围栏保留原结构。
- 生成schema移除supporting_quote，改用source_span_ids；程序解析后给Reviewer的resolved_support，仍保留全单元原文。
- 新增tests/test_source_spans.py的9项测试（含参数化）：版本/内容/证据失效、缺失/空/重复ID、表头/围栏/编号、
  原schema拒绝、去重/更新交付、审查输入准确还原、多引用顺序与重复文本不同位置。
- 既有依据、Reviewer及流程集成测试迁移为编号引用；原文回退和错误来源校验保留。
- 7固定候选步骤JSON字符总计1156→1071（-7.35%），非provider token对照；不能保证短句ID更省或总输入下降。
- 同问题12次预算全链路实测：10次请求完成（8生成+2审查），首次审查为第7次请求，
  无抄写或编号失效返工，两次审查均revise后原文回退。仍出现完整读取和不存在性规则返工。
  总计142.387秒；不宣称质量提高、误拒改善或因果性能收益。摘要见source-spans-verification.json。
- 显式启用本地真实BGE-small运行scripts/verify.sh：**185 passed in 45.50s**；
  Adapt81项中80通过/1跳过（BGE-M3），Ruff及格式通过。真实复测10次额外API请求，无建单，金额未知。


## 2026-11-22：相同问题真实全链条复测

保持deepseek-flash、12次上限、单次SDK/HTTP60秒、CallBudget180秒，问题原文与前三次复测一致。
生成6次共27.292秒，独立审查第7次等待152.343秒后被任务截止取消，外层TimeoutError，
原文回退完成；共7/12次请求、全程193.200秒（含MCP启动/清理）。一次SOURCE_SPAN_INVALID后修正。
没有审查结论，不能评价正确率。该超时与调用次数不足不同；60秒配置不是整次请求墙钟上限。
对照与各阶段耗时见full-chain-comparison-2026-11-22.md及对应脱敏JSON。
本次只做真实复测与文档记录，不改代码/配置，不重复离线回归；额外7次API请求，未建单，费用未知。


## 2026-11-22：冻结审查输入原样重放3次

从已保存生成者tool_calls及当前不变资料重建审查输入，11789字符与历史一致但不宣称历史字节一致。
冻结payload后3次发送相同SHA256，HTTPX直接请求，无SDK重试/生成/工具循环，每次独立180秒墙钟保护。
响应头0.392/0.230/0.249秒；前两次112.064/110.041秒完成，均revise；第三次60.277秒ReadTimeout，
收到200头但没有正文。主要等待在响应体阶段，JSON/schema解析毫秒级。
请求max_completion_tokens=2048，成功报告completion 24000/21349、reasoning 22237/20570，存在参数兼容疑点。
3次真实请求，无建单；冻结原文及完整输出保存在var/，脱敏时序见review-replay-2026-11-22.md/json。
新增显式付费诊断脚本scripts/replay-review.py，通过py_compile、Ruff及格式检查；未改变应用代码或配置。


## 2026-11-22：简化Reviewer输入三次重放

沿用长输入重放的模型、system提示、工具schema、输出限制及HTTPX诊断路径。
仅局部问题/候选/相关原文块，总消息11789→2906字符，prompt 5934→1846 token；非长度单因素消融。
三个相同短请求4.574/7.246/44.493秒完成，无超时，approve/approve/revise。
第三次认为额外保留记录/补查超出用户只问是否重复刷新的范围；审查尺度仍有差异。
生成655/1005/7262 token，推理598/948/7034，第三次依然超过请求2048，参数疑点未消失。
结果见review-short-comparison-2026-11-22.md/json；3次真实请求，无建单、不改应用配置。


## 2026-11-22：回答范围与三类审查问题

维持完整业务单元一次性交付，未实现片段筛选或自动上下文补齐。
Answer新增response_scope/scope_description，审查型procedure缺范围先返回RESPONSE_SCOPE_REQUIRED。
ReviewIssue新增category，blocking/context_needed/suggestion分别路由revise/clarify/approve，
组合优先级确定，保留具体问题和建议；error及关键类型不能降为suggestion。
Reviewer与用户原问题核对声明，局部回答仍须满足当前动作必要前提和警告。

新增tests/test_review_scope.py的14项用例（含参数化），并在test_reviewer.py扩展3项模拟全循环，
验证纯建议不返工、上下文不足单独反馈、缺范围先修正；原13项审查路径保留。
真实deepseek-flash选旧固定集3题，问题/标签不变，候选新增next_step范围：
valid-next-step 25.536秒revise；unsupported-relogin 9.520秒revise；valid-information 13.658秒ValidationError。
按预设标签1/3符合、2个正例均未放行、1个错误拦截，无效审查1次。
不宣称真实误拒改善；与旧7题仅比较相同ID，不能把小子集作为新整体正确率。
3次真实请求，无建单，费用未核算；逐题见review-scope-verification.json。

最终完整回归：显式启用本地真实BGE-small，**202项通过（59.70秒）**，比此前185项增加17项；
Adapt80通过/1跳过（BGE-M3），Ruff及格式检查通过。回归未额外调用付费生成模型。


## 2026-11-22：新范围/分类规则下完整与简化冻结材料各3次

旧候选、问题和证据不变，新增response_scope/scope_description/scope_contract、更新system和工具schema。
新旧非字节一致对照，每组3次请求体哈希一致；HTTPX路径与此前一致，参数/超时不变。
完整：150.061秒ValidationError、179.145秒revise、180.065秒墙钟TimeoutError；无放行，不宣称改善。
简化：11.250/0.705/40.018秒全部approve，其中第一次带非阻断suggestion；此前2approve/1revise。
新版完整有效响应completion25749/推理25145，短第三次5194/5137，2048输出参数疑点仍在。
报告见review-scope-replay-comparison.md/json。6次真实请求，无建单，不改应用代码，费用未知。
本轮仅诊断和文档，没有重新执行与该只读复测无关的完整回归，diff检查通过。


## 2026-11-22：同模型Reviewer真实参数修改与18次推理模式对照

新增model_options.py：官方DeepSeek走extra_body max_tokens防SDK重命名；其他provider保持max_completion_tokens。
Reviewer独立REVIEWER_MAX_OUTPUT_TOKENS（默认4096）、REVIEWER_REASONING_EFFORT（none/low/high，默认none），
本地.env已更新，无密钥输出，model与主Agent保持相同。生成参数也修正为真实max_tokens，推理模式未额外改动。
新增4项SDK HTTP契约测试，实际验证请求体无错误字段/包裹，Reviewer覆盖额度/effort有效，其他provider契约不变。
完整回归**206 passed in 60.67s**，Adapt80通过/1跳过，Ruff/格式通过。

两份冻结输入x三模式x三重复=18真实请求，统一32768 token和600秒；最多2并发，非流式HTTPX，无重试。
短输入各模式3/3可用并符合固定批准预期，均值none1.275/low6.459/high14.172秒。
完整输入结构有效各1/3，可用none1/3、low0/3、high1/3；预设严格一致0/0/1（各总3）。
none平均6.985秒，low134.009秒，high238.035秒；高2次、低1次推理耗尽32768导致length，无最终结果。
追加65536/900秒高推理173.683秒产生完整工具结果，但关键kind降为建议导致ValidationError；
另一次旧HTTP60诊断追加ReadTimeout60.449秒。本轮共20真实请求，无建单，金额未知。
这不是通用准确率测试，标签只针对两份固定候选；粗粒度判据、结构/引用有效性、原始verdict分别报告。
见reviewer-model-options.md与reviewer-modes-benchmark.json。复杂审查所有模式未通过稳定质量验收。


## 2026-11-22：Reviewer契约简化与成对候选

新增review_contract.py及reviewer-contract-simplification.md，模型只输出claim/evidence/span别名和三类finding，程序计算verdict与真实ID。
新增4条成对候选及repeat评测入口。一次真实成对运行（2正确+2错误）出现2个review_errors，2个有效结果均未误拒且错误未放行；由于无效输出原因未完成，不能称作准确率提升。
离线回归持续覆盖核心路由；完整材料仍全部交给Reviewer。

## 2026-11-22：完整冻结材料finding契约三次复测

同一候选及全部6块原文，用实际SDK、none、4096上限重放3次，不重新生成候选。
1.831秒无parsed工具调用；6.131秒schema通过但P/E归属不符；0.528秒issues=[]，程序approve。
可用1/3，超时0/3；唯一批准未发现已知分支问题，不宣称质量改善。
相对旧无推理可用仍1/3；旧直接HTTP/32768与本次SDK/4096不同，耗时不能作契约因果比较。
报告reviewer-findings-full-retest.md/json；3次额外API请求，无代码/配置改动，无建单。


## 2026-11-22：逐项Reviewer与短中长专用评测

修改前system/schema在代码修改前冻结，完整资料保持一次性交付。新版每个C0/步骤C项必须返回
supported/conflict/uncertain，重复/缺项/空列表均不可批准；只提交P原文编号，程序推导证据ID与verdict。
原始/未解析工具输出失败时保存到本地reviewer-invalid-outputs.jsonl，评测保留invalid_tool_calls，
不记录API Key、URL或隐藏reasoning。supported/conflict必须有有效依据，仍非语义证明。

新增12题短中长诊断集，每组4题，实际完整原文1/3/13块；4支持、5冲突、3未知，逐项标注。
首轮v1 48次发现三条未知样本把“保留未知”的正确说明误标，修正这三条候选为未经证实的肯定断言后，
全部前后48次正式重跑。v1原报告/hash保留，不混入正式成绩，不因模型返回改标签提高成绩。
共96次真实API请求，无建单、费用未知；数据不是盲测保留集。

正式同模型deepseek-flash、none、4096、SDK HTTP60秒、每次120秒、最多并发2，无重试。
前/后各24次：可用13→20，固定标签11→14，明确冲突有效revise4/10→7/10；
两臂正确候选有效误拒均0/8但各有1协议失败，明确冲突批准均0/10。
unknown精确clarify均0/6，新版均将无依据肯定断言判冲突，理由多要求先澄清，需人工核对分类语义。
长组可用2/8→7/8，标签2/8→5/8；平均3.457→2.878秒，中组略慢；
输入118574→117662、输出9902→8305 token。仅有效结果标签符合11/13→14/20，不能隐藏此分母变化。
基线11个失败：7坏JSON/3E-P归属错/1schema；新版4失败均坏JSON，无E-P父子字段。
报告reviewer-reliability.md/json和reviewer-reliability-audit.json，原输入/输出保留var，未推送GitHub。

最终显式启用本地真实BGE-small回归：**219 passed in 48.62s**（比前次206增加13项），
Adapt81项中80通过/1跳过，Ruff及格式检查通过；完整回归不额外调用付费生成模型。

## 2026-11-22：当前Reviewer配置全链路复测

使用当前代码同一问题、BGE-small和deepseek-flash，Reviewer默认none/4096，主Agent与Reviewer同model。
搜索→完整读取→服务查询→候选提交共4次生成请求，分别1.824、0.888、4.218、12.348秒；总计28.296秒。
Reviewer没有完成有效调用，reviews记录TypeError，最终按既有策略回退原文；因此不能算审查通过，也不能评价准确率提升。
相较此前同问题完整材料进入Reviewer后等待几十至150秒，本次更快是因为Reviewer在调用参数阶段失败并未实际完成审查，不能视为性能提升。
该结果暴露Reviewer参数适配仍有缺陷，必须先修复TypeError并用SDK请求契约回归，再做质量对照。
本次未修改代码/配置/索引，1次全链路真实请求序列，无建单，费用未知。


## 全链路TypeError根因纠正

无网络复现：实际计时脚本Model.bind_tools只接收schemas，拒绝extra_body，失败于真实SDK调用之前。
根因是测试包装器未透传关键字，并非已证实的LangChain/DeepSeek参数错误；旧归因撤回。
临时脚本修复**kwargs转发后假模型验证通过；实际SDK参数契约4项通过，未额外付费重跑。


## 全链路计时包装器修复后真实复测

修复测试bind_tools的**kwargs原样转发，新增scripts/diagnose-full-chain.py与AST隔离回归。
同问题12次额度，none/4096审查实际运行：3.933秒clarify→主Agent修订→4.932秒approve，
共7次请求、39.421秒，输出情景化答复非原文回退。人工仍发现设备/E102对象表述错误漏检。
不得把approve当完整事实验收；详见full-chain-fixed-wrapper.json及当前复测文档。
本次付费请求7次，无建单；包装器及SDK参数专项测试另行执行，不调用外部服务。


## 修复包装器后的同问题再次全链路复测

保持相同问题/模型/配置与12次调用上限，单独保留var/full-chain-reviewer-fixed-repeat.json。
本次27.709秒结束，实际5次生成请求：前三次完成搜索/完整读取/服务查询，
第4次成功返回但没有解析出的工具调用，第5次收到HTTP400 OpenAIInvalidRequestError。
未进入Reviewer、未得到最终答案，不能判断“把E102当设备”是否再次出现，也不能算审查改善或退步。
错误响应细节未保存，不猜测400原因；未修改代码/配置、未重跑挑选成功样本，无建单。
脱敏摘要见full-chain-fixed-repeat.json。


## 同问题HTTP400重复测试及根因

相同问题、配置和12次上限再次复测，26.991秒、5次请求，第5次再次400，未进入Reviewer。
服务错误明确指出：assistant的tool_calls之后缺少对应每个tool_call_id的tool消息。
第4次submit_answer参数为不完整JSON，SDK将其放入invalid_tool_calls而非tool_calls；
输出总计2048 token达到当前生成上限，工具参数在字符串中途结束。
应用只遍历reply.tool_calls，视作没有工具调用而追加HumanMessage，没有回复无效调用ID；
保留的assistant原始tool_calls仍参与下次请求，违反工具协议，服务因此返回400。
这不是随机服务错误或Reviewer拒绝：生成参数不合法触发了应用消息协议处理缺口。
原始记录var/full-chain-http400-repeat.json，脱敏摘要docs/full-chain-http400-repeat.json。
本轮只复测定位，不修改应用配置/代码，无建单。


## 无效工具调用HTTP400修复与真实重测

llm.ask现在为每个invalid_tool_calls ID追加INVALID_TOOL_ARGUMENTS的ToolMessage，不将其误判为普通文本。
混合有效/无效调用均返回协议要求的对应消息；候选与其他调用混合不能提前返回。
缺失或重复ID在本地MODEL_TOOL_CALL_ID_INVALID失败，避免继续发送无法满足协议的历史。
未执行无效调用，不修复或放行坏JSON，不改模型token/推理配置。

新增tests/test_invalid_tool_calls.py的4项回归，包含实际SDK+HTTP Mock检验后续HTTP消息ID完整，
单无效/混合调用、缺失/重复ID本地失败；相关5项专项通过。
真实同问题：第4次输出再次出现不完整submit_answer，程序补ToolMessage，第5次正常成功，无400；
随后因额外引用单元需完整读取而补读，Reviewer首次clarify，修订后approve。
总10次请求、41.721秒，reviewed_contextual_steps，无建单；原始var/full-chain-invalid-tools-fixed.json。
人工仍发现设备标识误写E102，Reviewer漏检，协议修复不等于语义质量验收。
完整回归224项通过（60.43秒），Adapt80通过/1跳过，Ruff/格式/diff通过。
脱敏摘要见invalid-tool-call-fix-verification.json。


## 事实来源与未知字段保护

新增facts.py、13项test_facts.py，Answer facts与步骤required_facts，实际ask校验来源及设备错误码混淆，
get_my_devices成功观察单独入账，Reviewer接收application_fact_state。unknown/conflicting不得包含已解析value。
窄规则/指定模式而非通用语言理解，来源存在不证明外部真实，普通文本除已知设备-E码模式外不作通用赋值检测。
完整回归237项通过（71.14秒），Adapt80通过/1跳过，Ruff/格式/diff通过。
真实同问题66.217秒、12次额度耗尽，格式/来源校验返工，未得最终答案；保留失败，不宣称任务质量改善。
原记录var/full-chain-fact-provenance.json，摘要fact-provenance-verification.json，未建单、未推送。

## 事实来源校验20次额度复测

相同问题只提高max_calls至20，118.129秒耗尽，无最终答案。前3次为搜索/完整读取/服务状态，
第15次独立审查，其余主要为候选schema/事实来源修正；无400、无建单。
最后提交经本地相同来源校验仍FACT_SOURCE_NOT_CONFIRMED，原因包含歧义“新设备E102”未经显式确认。
逐次目的与耗时见fact-budget20-verification.md/json。未修改默认配置或应用代码。


## 程序事实编号替代模型重填来源

Answer移除facts（旧字段明确拒绝），新增fact_refs/clarification_fields，步骤required_fact_refs，
系统初始消息及后续工具反馈均包含当前fact_catalog。字段内容指纹编号，观察更新/冲突失效旧引用；
unknown/conflicting不满足确定动作依赖，结构错误具体到字段路径，不暴露模型输入全文。
Reviewer使用程序编号账本；设备-E码已知文本拦截保留并补具体修正提示。
7项test_fact_references.py（含参数化）＋既有回归：244项通过（47.57秒），Adapt80通过/1跳过。
最终只增强device_id错误字段提示，相关24项专项重新通过，不额外付费重跑。
同问题20次预算实测：10次/60.224秒，revise→修订→approve，无source重填返工，
2次设备赋值拦截、1坏JSON修正；旧20次/118.129秒耗尽。单次随机对照非因果/普遍成功率证明。
无建单、无400，原始var/full-chain-fact-refs-20.json，摘要fact-references-verification.json。


## 2026-11-23：事实编号后的同问题全链条复测

20次上限、同模型、Reviewer none/4096、SDK60秒/任务180秒，未修改代码配置。
10次请求、45.774秒，生成27.365秒，Reviewer5.298+3.949=9.247秒。
首次设备E102赋值及未确认依赖被程序分别拦截；首次审查revise，修订后approve。
最终保留设备/错误码未知及条件分支；无400/超时/坏JSON，无建单。
逐次目的及用量见full-chain-2026-11-23.md/json。对上次60.224秒是单次随机观测，非性能因果证明。
本轮仅测试和文档记录，未重复离线回归；额外10次真实请求，费用未知。


## 2026-11-23：本轮GitHub推送前验收

显式指定已下载的本地BGE-small执行scripts/verify.sh，Ruff/格式通过，
**244 passed in 49.92s**；Adapt81项中80通过/1跳过（BGE-M3）。未重新发起付费生成测试。
发布仅包含源码、测试、合成评测集/冻结基线、显式付费诊断脚本和脱敏正式报告。
扫描待发布内容未发现当前API Key、私钥、真实工单编号或本机用户绝对路径。
.env及其变体、权重、数据库、索引、checkpoint、原始请求/问答、失败输出、本机代理及虚拟环境不上传；
.env.example作为无凭据模板保留。分支和许可证状态不变，不标记完整v1.0或生产发布。

## 2026-11-23：任务级记忆

- 离线 CLI 回归使用独立进程和真实 stdio MCP。验证原任务续聊、用户登记的失败步骤、切换 macOS 后隔离 Windows 上下文、模拟用户权限隔离以及问答期间无工单写入。
- 模型替身验证事实账本和操作结果被注入当前轮，尝试引用上一轮的证据编号会被拒绝。旧应用库升级保留既有任务、授权动作及工单。
- 真实生成模型验证使用临时数据目录、合成 VPN 问题及离线索引。两轮在不同进程以同一 `task_id` 运行，各消耗一次请求。第二轮根据“还是不行”、用户登记的操作和持久记忆，正确复述 Windows 11、客户端 2.0、E102 及“刷新设备登记失败”。此案例验收记忆读取，不评估操作答案和审查质量。
- 显式启用本地真实 BGE-small 后运行 `scripts/verify.sh`。Ruff 与格式检查通过，项目 **248 项通过**，Adapt **80 项通过、1 项跳过**。

## 2026-11-23：从真实 LLM 问答到授权建单

- 草稿保存和授权分开。回归覆盖自然语言“同意”无写入、未确认时 `resume` 返回 `NO_PREPARED_ACTION`、跨用户确认被拒、旧草稿失效，以及授权 payload 与业务库 payload 一致。
- 初次真实模型验证发现，模型在自由描述中把手册建议写成了用户已经做过的检查。最终契约只让模型决定是否拟单并填写标题与分类。应用从用户原话、环境事实和实际操作记录构造交接内容，证据编号来自检索与当前设备范围内的任务记忆。
- 故障注入使用真实 stdio MCP。业务库提交后断开响应，动作状态记为 `unknown`。新进程 `resume` 及再次确认同一草稿都复用同一操作与工单编号，业务库只有一张工单、一条账本记录和一个创建事件。
- 最终契约使用本地真实 BGE-small 和真实生成模型复跑，首轮资料问答 5 次模型请求，第二轮拟单 4 次请求。开启真实 BGE-small 测试的 `scripts/verify.sh` 通过，项目 **251 项通过**，Adapt **80 项通过、1 项跳过**。

## Web 与真实模型五场景验收

2026-11-23，使用已配置的 `deepseek-flash` 和本地 BGE-small CPU。运行 `uv run python scripts/verify-web-demo.py` 可复跑。脚本经 Web ASGI 接口触发真实模型、stdio MCP 和 SQLite。每个场景使用独立的临时索引与数据库，每轮生成和 Reviewer 共用默认上限 8 次请求。脚本显式调用付费模型，逐轮答复、审查结果和调用次数记录在本地报告。

初次运行的成功结案场景耗尽了模型预算。复查发现模型重复查找、终答 JSON 截断，以及事实保护规则误判“设备登记页面”附近的 E102。调整了终答范围和工具使用提示，收窄了设备编号断言规则。后续运行发现切换设备后，模型可能查询账户内的旧 Windows 设备档案。已在工具声明和执行两处按任务设备上下文限制该查询，并加入相应回归。

最终运行 **5/5 通过**，报告为 `var/web-demo-final.json`。调用次数包含生成和审查，按场景内的问答轮次列出。

| 场景 | 每轮模型请求数 | 核对结果 |
|---|---|---|
| 缺信息澄清 | 1 | 追问适用条件，零业务写入 |
| 排障成功 | 8、2 | 首轮使用原文回退提供有出处的操作，次轮确认恢复，零业务写入 |
| 失败转人工 | 2、2 | 同一任务拟单沿用环境、操作和证据，确认前零写入，确认后恰好一张工单 |
| 切换设备 | 1、1、1 | macOS 续问未沿用旧版本、错误码或操作记录，零业务写入 |
| 提交后响应丢失 | 2、3 | 重建应用并重试确认，返回相同操作和工单，工单、账本、事件各一条 |

排障成功场景首轮触及上限，最终采用完整流程的原文回退。五个合成场景的单次通过记录了本次交付结果。前两轮失败报告仍保存在本地。

另使用真实 Chromium、配置的生成模型和本地 BGE 完成浏览器验证。页面展开了手册原文，登记失败并核对草稿，确认后触发 MCP 提交成功但响应丢失。刷新页面后恢复到同一工单，再次刷新仍展示原编号。

Ruff 和格式检查通过。启用真实本地 BGE 的完整回归通过，项目 **254 项通过**，Adapt **80 项通过、1 项跳过**。浏览器脚本通过语法检查，构建出的 wheel 包含 Web 静态资源。

## 多轮澄清记忆与工单闭环

- 本地回归覆盖澄清字段持久化、旧 schema 的读取、未经询问的简短数字不覆盖已有版本、重置后忽略上一设备的澄清，以及 Reviewer 回退时不把未确认建议展示成可登记的下一步。Ruff 检查和格式通过，项目 **259 项通过、1 项跳过**，Adapt **80 项通过、1 项跳过**。项目跳过的本地 BGE CPU 验收随后单独启用并通过。
- 使用真实生成模型、本地 BGE 和 Web ASGI 接口复跑 `clarification_memory_handoff`。首轮询问客户端版本，重建应用后只收到 `2.0`，事实账本保留 Windows 11、E102 并补齐版本。第二轮给出已审查且有出处的操作。登记失败后拟单，确认前工单、账本和事件均为零。模拟提交后响应丢失，重建应用后恢复同一工单，重复确认仍只留一张工单、一条账本和一个创建事件。
- 最终 Web 验收三轮共 **7 次模型请求**，分别为 **1、5、1** 次，含 Reviewer，墙钟时间 **41.75 秒**，完整报告为 `var/agent-memory-web-review-retry.json`。早期报告含澄清误路由和 Reviewer 未返回可用结果导致回退的记录。在线审查只在输出校验失败且预算还有余量时补提一次，超出后仍安全回退。对照结果见 [Agent 决策评测](agent-decision-evaluation.md)。

## VPN 续问分流与故障范围记忆

- 真实模型与本地 BGE 的 7 个冻结续问用例全部通过。三个 Web API 对照任务重建应用后共享同一末轮用户输入，分别追问、引用手册给出下一步和建议转人工。最后一项在显式请求后生成草稿，经确认后模拟响应丢失并恢复同一工单。
- Ruff 与格式检查通过。项目回归 **261 项通过、1 项跳过**。Adapt **80 项通过、1 项跳过**。实验口径与失败原因见 [VPN 续问评测](vpn-followup-evaluation.md)。

## VPN 服务侧状态对照

固定 Windows 11、VPN 2.0、E102 及刷新失败记录，只更换业务 MCP 的演示状态。Web API 验证了正常时转人工、整体故障时暂停本机排查并提供恢复后复测指引，以及查询不可用时明确状态未知。三组均保留排障记录和本轮观察，未生成草稿或工单。离线回归 **262 项通过、1 项跳过**，Adapt **80 项通过、1 项跳过**。复跑命令见 [VPN 续问评测](vpn-followup-evaluation.md)。

## A401 与双用户 Web 会话

冻结的三个账号续问用例从 **1/3** 提升到 **3/3**。真实模型和本地 BGE 的 Web API 验收覆盖 Alice 的 VPN 任务与 Bob 的 A401 任务。测试通过两个独立会话检查账号任务、草稿确认与恢复的访问边界，并验证 Bob 的工单只写入一次。离线项目回归 **263 项通过、1 项跳过**，Adapt **80 项通过、1 项跳过**。详见 [A401 对照与复跑](account-followup-evaluation.md)。

## 办公软件权限分流

冻结的四个多轮任务最终 **4/4 通过（9/9 轮）**。基线 **3/4**，漏项为功能访问引用了安装章节。最终 Web API 验收用真实模型、本地 BGE 和 stdio MCP 验证三种权限处置，并在许可证申请提交后中断响应，恢复同一工单。项目回归 **265 项通过、1 项跳过**，Adapt **80 项通过、1 项跳过**。另行启用的真实 BGE 检索回归通过。详见 [软件权限评测](software-permissions-evaluation.md)。

## 本地账号生命周期

使用真实模型、BGE、Web API 和 stdio MCP，管理员新增普通账号，新账号登录并完成软件许可证申请。另一账号不能读取该任务、确认草稿或恢复工单。本人确认及恢复后，业务库仍只有一张工单。管理员停用该账号后，旧会话的下一次请求被拒绝，新登录也被拒绝，已经提交的工单保留原归属。另用离线测试验证重建应用实例后账号信息不丢失，停用在两个实例的会话中都立即可见。复跑步骤见 [账号管理](account-management.md)。

`scripts/verify.sh` 全量回归 **267 项通过、1 项跳过**。Adapt **80 项通过、1 项跳过**。Ruff、格式检查与 Web JavaScript 语法检查通过。

## 求职演示验收

- 在新 uv 虚拟环境与空数据目录验证本地启动步骤。清空模型密钥后，Web 可通过真实 stdio 知识 MCP 完成离线检索。
- 使用真实生成模型和本地 BGE 复跑 `vpn_followup_decisions` 与 `vpn_service_status_decisions`。验证页面共用的 VPN 输入、结构化登记状态、三个服务状态分支、已持久化的决策轨迹和工单恢复。浏览器还验证了模型自主检索的工具轨迹，以及「未登记 → 重连仍失败 → 工单确认 → 模拟响应丢失 → 恢复」的完整交互。
- 项目回归 **267 项通过、1 项跳过**，Adapt **80 项通过、1 项跳过**。另行复跑新版 VPN 与 Web 测试 **6 项通过**。发布录屏使用独立的新环境和合成资料。 [演示录屏](assets/vpn-demo.mp4)
- 全量 Web API 验收使用真实生成模型、本地 BGE、stdio MCP 和隔离数据库，**11/11 个场景通过，共 44 轮**。VPN 主线 6 轮使用 2 次模型请求，分别录入首轮上下文与生成草稿。中间 4 轮由程序按手册分流。公司 VPN 正常、整体故障和状态待确认三种续问均使用 0 次模型请求。工单验收核对确认前零写入，以及模拟响应丢失后恢复和重复确认仍指向同一工单，列表只有一条记录，详情只有一个创建事件。复跑命令为 `uv run python scripts/verify-web-demo.py --report var/job-demo-verification.json`。
- 演示服务重新启动后，验证了管理员和两名成员的登录，以及相应的账号管理、任务和工单接口。约 67 秒的 H.264 录屏整理为可快速开始播放的 MP4，并完成全片解码校验。
