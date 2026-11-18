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
