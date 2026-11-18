# 真实 CPU embedding 接入

本轮选用 `BAAI/bge-small-zh-v1.5`，512 维、CPU FP32、batch 1、默认 2 线程。
相比现有 BGE-M3，它更适合当前约 8 GiB 内存的机器；真实加载内存和延迟必须以实际报告为准。
使用官方 BGE 的 CLS pooling、查询指令和 L2 归一化；文档不添加查询指令。
不会在构造或查询时自动联网下载，也不会失败后偷偷切回 Fake。

## 安装与下载

在能够访问 PyPI、PyTorch CPU 轮子源和 Hugging Face 的普通 WSL 终端运行：

```bash
bash scripts/install-embedding-cpu.sh
```

CPU 推理依赖作为项目可选项 `embedding` 纳入 `uv.lock`，包括 CPU torch、transformers 和模型加载依赖。
也可以直接执行 `uv sync --locked --extra embedding --group dev` 安装；PyTorch 使用明确的 CPU 轮子源。
后续同步依赖时保留 `--extra embedding`。项目的 `scripts/verify.sh` 使用 `--inexact`，
保留已安装的可选依赖。离线测试使用 `.venv/bin/pytest` 即可。

下载固定模型提交 `7999e1d3359715c523056ef9478215996d62a620`。
命令输出 model_path 与内容 SHA256。将输出的绝对 model_path 写入本地 `.env`：

```dotenv
EMBEDDING_BACKEND=bge-small-cpu
EMBEDDING_MODEL_PATH=/实际输出的绝对快照目录
EMBEDDING_MAX_LENGTH=512
EMBEDDING_CPU_THREADS=2
EMBEDDING_QUERY_TIMEOUT_SECONDS=120
```

不需要事先提供模型路径；embedding-prepare 会下载并生成路径。
`embedding-prepare` 默认固定到上述提交；只有显式指定 `--revision` 才会更换下载版本。
使用安全张量文件，禁止远程代码，查询仅从本地文件加载。
模型目录不上传 Git；下载和重建应在 MCP 启动前完成。

## 重建和验收

```bash
.venv/bin/helpdesk build-index
.venv/bin/helpdesk retrieval-eval
.venv/bin/helpdesk retrieve-debug '换电脑后 VPN 报 E102' --os-name 'Windows 11' --client-version '2.0'
.venv/bin/helpdesk mcp-smoke
```

先前 Fake 索引必须重建；重建发布前失败会保留旧指针，不得用旧 Fake 索引冒充新模型结果。
索引记录模型文件内容指纹、维度、编码模板与最大 token 数；更换权重、tokenizer 或编码配置拒绝旧索引。
构建复用同一模型做索引加载校验，避免在内存中同时加载两份权重。
知识 MCP 继承明确的本地模型路径、线程及 token 配置，不继承生成模型密钥；加载和查询使用独立可配置超时。

报告写入 `var/retrieval-evaluation.json`，包含逐题业务单元排序、Hit@1/3、MRR、过滤违规、
加载时间、查询时间、进程峰值 RSS 和截断计数。规则详见 `data/evaluation/README.md`。
构建报告中的 encoding_stats 记录文档截断，评测中的统计主要记录该进程的查询截断。
RSS 是整个进程的峰值，不等同于模型净内存。

## 2026-11-17 实测结果

网络恢复后，已下载固定提交的全部六个模型文件并完成真实 CPU 推理。
本机 `.env` 已切换为 `bge-small-cpu` 并指向本地快照；原 Fake 索引保留在旧目录。
完整逐题结果保存在版本化的 [基线报告](retrieval-baseline.json)，运行报告位于 `var/retrieval-evaluation.json`。
报告包含问题集和知识源内容哈希，权重及 tokenizer 的联合 SHA256 为
`74a88e2df7d2de6d4453054164fa343957ca78b8c41d66de476189210b03af64`。

| 检查 | 结果 |
|---|---|
| 真实索引 | 42 × 512，CPU FP32，构建 13.236 秒，42 份编码输入均未截断 |
| 开发集 | 6 题，Hit@1 / Hit@3 均 5/6，MRR 0.875 |
| 保留集 | 6 题，Hit@1 / Hit@3 均 6/6，MRR 1.0 |
| 范围过滤 | 两组均 0 条跨系统、版本、产品或撤回资料违规 |
| 查询编码 | 12 次，截断 0 次 |
| 资源与耗时 | 加载 4.914 秒；进程峰值 RSS 516.39 MiB；开发/保留集查询中位耗时 38.286 / 29.222 ms |
| 真实 stdio MCP | 冒烟通过；Windows 11 / 2.0 的 E102 原文流程完整返回 6/6 块（limit=10） |

唯一未进入 Top-3 的开发题是 `dev-license`：“软件申请通过了，启动却说没有可用授权席位。”
正确单元 `handbook-software:license` 排第 4。保留该失败样例，不修改标签、查询或阈值来提高成绩。
本轮达到预设的两组 Hit@3 ≥ 0.8 且范围违规为零的门槛。
这些是小样本、提供了结构化适用条件的向量检索检查，不证明真实企业效果、未知问题拒答、
答案支持性或 graph/hybrid 相对收益；耗时是本机观测，不是负载性能报告。
`bridge.semantic_quality_verified` 继续保留 false，避免单次小样本达标被解释为通用质量认证。

真实模型回归可显式执行，不会在测试期间下载：

```bash
ITAGENT_TEST_EMBEDDING_MODEL=/实际模型快照目录 bash scripts/verify.sh
```


## 2026-11-18：完整正文与 token 超限细分

当前编码输入已改为“标题＋章节路径＋适用条件＋继承的前提/警告＋本块完整正文”。
先保留原分块，仅对完整输入超过512 token的块继续细分；模型不会静默截断文档。
原42块中的网络调查、MFA、许可证三个原块需细分，共生成52块（39块原ID保持）。
标题路径、原编号、来源行、原块标识、细分序号、前后块及业务单元成员保留；
步骤句内续段明确标记，表格子块重复表头。无法安全容纳的单表格行、代码围栏或背景直接报错。
详细规则与边界见 [检索设计](rag-design.md)。旧索引因模板/切分版本变化需重建。

新报告见 [正文编码逐题结果](retrieval-body-baseline.json)，上一轮的 retrieval-baseline.json 保留不变。
知识源、模型文件和问题集哈希均未变化，不修改查询、标签或门槛。
保留集已在上一轮查看，本次仅作为固定回归集，不再是新的独立盲测。

| 指标 | 原输入 | 完整正文＋超限细分 |
|---|---|---|
| 许可证题正确单元排名 | 第4 | **第2** |
| 开发集 Hit@1 | 5/6 | 5/6 |
| 开发集 Hit@3 | 5/6 | **6/6** |
| 开发集 MRR | 0.875 | 0.9167 |
| 保留集 Hit@1 / Hit@3 | 6/6 | 6/6 |
| 范围违规 | 0 | 0 |
| 索引块数 | 42 | 52 |
| 文档截断 | 0（部分正文未编码） | 0（各块正文完整编码） |

本次构建11.441秒、模型加载4.343秒、进程峰值RSS 473.92 MiB，
开发集查询中位31.285 ms、固定保留集29.861 ms；最大编码长度498 token。
时间和内存受运行环境影响，不能据此宣称性能提升。
真实MCP查询原许可证问题可完整补齐许可证业务单元3/3块（limit=10）。
原问题已改善但仍不是第一名；本轮同时调整了正文表示和必要细分，未做消融实验，不将收益归因于某一单项。
