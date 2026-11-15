# Domain RAG Pipeline

这是一个可配置、可测试、可迁移到不同业务领域的两路 RAG 框架。它把原番茄项目中可复用的算法流程抽成领域无关核心，同时把番茄实体类型、别名、关系分组、图遍历规则和回答约束移入领域配置。

框架固定保留两条检索路线：

1. `graph`：对结构化查询计划执行确定性的实体链接、关系过滤和一跳/受限两跳图检索；
2. `vector`：把语料、QA 以及自定义知识源转换成统一记录，放入同一个向量索引并竞争同一个 Top-K。

框架本身不绑定任何 LLM SDK。查询规划器和答案生成器都是可注入协议，因此同一套检索算法可以接云端模型、本地模型、规则系统或测试替身。仓库内置番茄领域配置，并继续兼容原有 `TomatoAdapter` 和旧命令。

## 本次重构的结论

项目已经从“番茄专用适配层”重构为以下分层：

```text
业务应用 / API 服务
        │
        ▼
RAGPipeline                         端到端编排，schema 1.0
  ├─ QueryPlanner                   可注入：问题 → 查询计划
  ├─ RetrievalPipeline              确定性、可单独测试的检索核心
  │    ├─ GenericGraphAdapter       graph 路
  │    ├─ KnowledgeVectorRetriever  vector 路
  │    └─ HybridRetriever           隔离、融合、配额与上下文预算
  └─ AnswerGenerator                可注入：证据包 → 答案
        │
        ▼
DomainSpec + 数据 + 插件
  ├─ 领域 TOML                     实体类型、别名、图策略、检索参数
  ├─ 四列图谱 TSV
  ├─ corpus / QA 内置适配器
  └─ 自定义 KnowledgeSourceAdapter
```

核心原则是：算法流程保持稳定，领域差异通过配置、数据和插件注入。迁移到新领域不需要复制 `HybridRetriever`，也不需要在核心代码里新增 `if domain == ...`。

## 与旧架构相比改了什么

项目经历了两步收敛：

- 原始实现包含图谱、语料、QA 三条独立召回路线；
- 第一阶段把语料和 QA 合并为一个物理索引和一个全局向量 Top-K，形成 `graph/vector` 两路；
- 本次把两路算法进一步抽象为多领域 pipeline，并保留番茄作为内置领域实现。

本次可见的主要变化如下。

| 范围 | 以前 | 现在 |
|---|---|---|
| 领域定义 | 实体类型、别名、桥接关系散落在番茄代码中 | `DomainSpec` + TOML 严格配置 |
| 图谱实现 | `TomatoAdapter` 专用实现 | 新增 `GenericGraphAdapter`；旧适配器保留兼容 |
| 知识源 | corpus/QA 写死 | `KnowledgeSourceAdapter` 插件协议，corpus/QA 是内置插件 |
| 向量检索 | corpus、QA 曾分别召回 | 所有知识记录进入同一索引、竞争同一 Top-K |
| 编排 | 调用方自行拼接 | `RetrievalPipeline` 与 `RAGPipeline` 提供稳定入口 |
| 模型依赖 | 默认假设上游自行处理 | `QueryPlanner`、`AnswerGenerator` 明确成为注入接口 |
| 命令行 | `demo.py` 只服务番茄 | 新增跨领域 `rag-pipeline` 命令；旧命令继续可用 |
| 分发 | 仅仓库脚本，`package=false` | 可构建/安装的 `domain-rag-pipeline` 5.0.0 包 |
| 索引契约 | knowledge index format 2，record schema 1 | format 3，record schema 2，记录领域和任意来源类型 |
| 测试 | 主要覆盖番茄 | 增加非番茄领域、自定义来源、端到端编排和通用 CLI 测试 |

## 为什么这套设计可以跨领域

领域无关核心只关心几个稳定概念：

- 一个严格的查询计划；
- 一个实现 `GraphRetriever` 的图检索器；
- 一个实现 `VectorRetriever` 的向量检索器；
- 两路候选的去重、RRF、配额与字符预算；
- 带来源、模拟/验证状态和诊断信息的统一证据；
- 可注入的规划和答案生成组件。

番茄、海洋养殖、设备运维或法律条款的差异，则由以下内容描述：

- 领域 ID、展示名和合法实体类型；
- 图谱实体、关系、分组及别名；
- 哪些谓词允许作为两跳桥梁；
- 召回数量、分路配额和上下文预算；
- 各知识源如何转换成 `KnowledgeRecord`；
- 规划器提示词和答案生成器的具体实现。

当前测试中已经使用独立的 `marine_health` 领域验证了整套流程，并使用 `manual` 自定义知识源验证了无需修改核心即可加入第三种向量资料类型。

## 安装与环境

项目要求 CPython 3.11，使用 uv 管理环境。

只运行核心、Fake Encoder 和单元测试：

```powershell
uv sync --group dev
uv run python -m unittest discover -v
uv run ruff check .
```

使用真实 BGE-M3 建库或检索：

```powershell
uv sync --extra embedding --group dev
```

常用环境变量：

| 变量 | 默认值 | 含义 |
|---|---|---|
| `BGE_M3_MODEL` | `BAAI/bge-m3` | manifest 中记录的模型身份 |
| `BGE_M3_MODEL_PATH` | 空 | 本地模型目录；不改变模型身份 |
| `BGE_M3_REVISION` | 空 | 固定模型 revision，生产环境建议设置 |
| `BGE_M3_DEVICE` | `cuda` | `cpu`、`cuda` 或 `cuda:<index>` |
| `BGE_M3_USE_FP16` | `true` | CPU 模式会自动关闭 FP16 |
| `BGE_M3_BATCH_SIZE` | `4` | 编码批大小 |
| `BGE_M3_MAX_LENGTH` | `512` | 最大 token 长度 |
| `BGE_M3_CACHE_DIR` | 空 | 模型缓存目录 |
| `BGE_M3_QUERY_PREFIX` | 空 | 查询前缀；变化后需要重建索引 |
| `BGE_M3_DOCUMENT_PREFIX` | 空 | 文档前缀；变化后需要重建索引 |

安装后推荐从公共包导入：

```python
from rag_pipeline import DomainSpec, GenericGraphAdapter, RetrievalPipeline
```

顶层旧模块仍然存在，是为了避免一次性打断原项目调用方；新业务代码不要再依赖番茄专用实现作为核心入口。

## 离线建库流程

```text
领域 TOML
    │
原始知识源 ── KnowledgeSourceAdapter.load()
    │
    ▼
统一 KnowledgeRecord
    │  retrieval_text 只用于向量编码
    │  content/metadata/payload 用于命中后返回与追踪
    ▼
EmbeddingEncoder.encode_documents()
    ▼
L2 归一化向量 + records.jsonl + manifest.json
    ▼
一个领域对应一个 knowledge index
```

manifest 会记录数据源文件指纹、领域 ID、模型 ID/revision、编码配置、文档模板版本、记录 schema、维度和精度。任何影响向量含义或记录解析的内容变化，加载时都会被识别为过期索引并要求重建。

## 在线执行流程

```text
用户原始问题
   │
   ▼
QueryPlanner.plan(question, domain_schema)
   │  schema 3.0 查询计划，必须原样保留 question
   ▼
RetrievalPipeline.retrieve(plan)
   ├─ graph：实体回验 → 图谱硬查询
   └─ vector：原问题 + 可选 semantic_query → 一次查询编码批次
                 → 所有知识源统一 Top-K
   │
   ▼
路内去重 → RRF → graph/vector 配额 → 完整记录字符预算
   │
   ▼
schema 4.0 证据包
   │
   ▼
AnswerGenerator.answer(question, evidence_package)
   │
   ▼
schema 1.0 PipelineResult
```

`RetrievalPipeline` 是线上服务可复用的确定性核心。`RAGPipeline` 只在其外层增加规划与答案生成，不隐藏模型行为。

## 领域配置 DomainSpec

领域配置使用标准 TOML，未知字段会直接报错，避免拼写错误被静默忽略。以下是一个非番茄示例：

```toml
[domain]
id = "marine_health"
display_name = "Marine Animal Health"
entity_types = ["MARINE_DISEASE", "SPECIES", "TREATMENT"]

[graph]
alias_predicates = ["also_known_as"]
name_prefixes = []
root_entities = ["aquatic animal"]
bridge_predicates = ["affects"]
max_expansion_degree = 40

[graph.aliases]
"WSSV" = ["white spot syndrome virus"]

[graph.group_labels]
CAUSE = "Causes"
CONTROL = "Control"
SYMPTOM = "Symptoms"

[retrieval]
graph_candidates = 8
vector_candidates = 8
graph_quota = 8
vector_quota = 8
max_evidence = 16
max_context_chars = 8000
rrf_k = 60

[answer_policy]
rules = [
  "evidence_only",
  "disclose_insufficient_evidence",
  "do_not_treat_mock_as_evidence",
  "do_not_invent_numeric_conditions",
]

[metadata]
owner = "marine-platform-team"
```

配置字段含义：

| 字段 | 作用 |
|---|---|
| `domain.id` | 稳定领域标识，必须与知识记录和索引一致 |
| `domain.display_name` | 证据上下文中的可读名称 |
| `domain.entity_types` | 规划器可输出的实体类型白名单 |
| `graph.alias_predicates` | 从图中建立双向别名映射的谓词 |
| `graph.aliases` | 配置补充别名；目标必须是图中真实实体 |
| `graph.name_prefixes` | 允许的名称前缀变体，例如“番茄” |
| `graph.root_entities` | 两跳扩展时不能作为中间节点继续发散的根实体 |
| `graph.bridge_predicates` | 允许开启第二跳的第一跳谓词 |
| `graph.max_expansion_degree` | 中间节点最大邻接度，限制爆炸式扩展 |
| `graph.group_labels` | 关系组的展示名 |
| `retrieval.*` | 候选数、路由配额、最终条数、字符预算与 RRF 常数 |
| `answer_policy.rules` | 框架支持的安全规则 ID，不能写任意提示词 |
| `metadata` | 所有者、版本等不参与算法的附加信息 |

内置番茄配置位于 `domains/tomato.toml`，通过 `get_tomato_spec()` 加载。

## 图谱 TSV 契约

`GenericGraphAdapter` 使用 UTF-8 四列 TSV：

```tsv
subject	predicate	object	group
white spot	affects	shrimp	SYMPTOM
water exchange	controls	white spot	CONTROL
```

要求：

- 表头必须严格为 `subject predicate object group`，顺序不能改变；
- 每个字段非空，不支持单元格内换行或额外列；
- 重复边会合并，但所有原始行号都会保留；
- 证据 ID 由领域和边内容稳定计算；
- 配置、图文件内容都会进入 graph version；
- 图过滤使用真实 `group` 和 `predicate`，不会让 embedding 猜测关系方向；
- 两跳只允许穿过 `bridge_predicates`，并受根节点及最大度数限制。

## 统一知识源与向量索引

### 内置 corpus 格式

每行一个 JSON 对象：

```json
{
  "chunk_id": "manual-001",
  "title": "White spot management",
  "text": "Monitor pond conditions.",
  "source": "manual://chapter-3",
  "domain": "marine_health",
  "is_mock": false
}
```

`chunk_id`、`text`、`source` 必需；`title`、`domain`、`is_mock` 可选。没有 `domain` 时由加载器填入当前领域，显式写错则拒绝。编码文本为 `title + text`。

### 内置 QA 格式

每行一个 JSON 对象，必需字段为：

```json
{
  "id": "qa-001",
  "question": "How is white spot managed?",
  "reference_answer": "Check water conditions.",
  "evidence": "The field record reports regular monitoring.",
  "entities": ["white spot"],
  "question_type": "management",
  "source": "dataset://qa-001",
  "domain": "marine_health",
  "is_verified": true,
  "is_mock": false
}
```

QA 编码文本为 `question + entities + question_type`；参考答案和长证据不会进入 embedding，但会完整保存在命中内容中。这样避免“答案措辞相似”主导检索，同时保留回答所需资料。

### 自定义知识源插件

新增文档库、标准条款、工单等来源时，实现以下协议即可：

```python
class ManualSourceAdapter:
    source_kind = "manual"
    template_version = "manual-title-body-v1"

    def load(self, path, *, domain, on_error="raise"):
        # 返回 (Sequence[KnowledgeRecord], Sequence[issue])
        ...
```

每条 `KnowledgeRecord` 必须满足：

- `id` 使用 `<source_kind>:<native_id>` 命名空间；
- `source_kind` 与注册表 key 一致，且不能包含冒号；
- `domain` 与本次建库领域完全一致；
- `retrieval_text` 是用于编码的非空文本；
- `content` 是命中后提供给答案生成器的内容；
- `source` 可追踪原始资料；
- `metadata` 用于证据解释，`payload` 保存需要的原始字段。

框架会拒绝跨领域记录、适配器类型错配、重复 ID 和非法记录对象。自定义适配器通过 Python API 注册；通用 CLI 为避免动态导入任意代码，只内置 `corpus` 和 `qa`。

## Python API 示例

### 建立统一索引

```python
from rag_pipeline import (
    BgeM3EmbeddingEncoder,
    CorpusSourceAdapter,
    DomainSpec,
    QASourceAdapter,
    build_knowledge_index,
)

spec = DomainSpec.from_toml("domain.toml")
encoder = BgeM3EmbeddingEncoder()
sources = {
    "corpus": "data/corpus.jsonl",
    "qa": "data/qa.jsonl",
}
adapters = {
    "corpus": CorpusSourceAdapter(),
    "qa": QASourceAdapter(),
}

build_knowledge_index(
    "indexes/knowledge",
    encoder=encoder,
    sources=sources,
    adapters=adapters,
    domain=spec.domain_id,
)
```

### 执行确定性检索

```python
from rag_pipeline import GenericGraphAdapter, KnowledgeVectorRetriever, RetrievalPipeline

graph = GenericGraphAdapter("data/graph.tsv", spec)
vector = KnowledgeVectorRetriever.load_sources(
    "indexes/knowledge",
    encoder=encoder,
    sources=sources,
    adapters=adapters,
    domain=spec.domain_id,
)
retrieval = RetrievalPipeline(spec, graph=graph, vector=vector)

plan = {
    "schema_version": "3.0",
    "question": "How should white spot in shrimp be managed?",
    "entities": [{
        "mention": "white spot",
        "entity_type": "MARINE_DISEASE",
        "canonical_name": "white spot",
        "confidence": 0.97,
    }],
    "intent": "CONTROL",
    "graph_query": {
        "relation_groups": ["CONTROL"],
        "predicates": [],
        "direction": "incoming",
        "max_hops": 1,
    },
    "semantic_query": "white spot shrimp control",
}

evidence_package = retrieval.retrieve(plan)
```

### 注入规划器和答案生成器

```python
from rag_pipeline import RAGPipeline

class MyPlanner:
    def plan(self, question, *, domain_schema):
        # 调用任意模型，并返回 schema 3.0 字典。
        # question 字段必须与输入完全一致。
        ...

class MyAnswerGenerator:
    def answer(self, question, *, evidence_package):
        # 调用任意模型；应消费结构化 evidence 和安全约束。
        ...

pipeline = RAGPipeline(
    retrieval,
    planner=MyPlanner(),
    answer_generator=MyAnswerGenerator(),
)
result = pipeline.run("How should white spot in shrimp be managed?")
```

框架不提供一个“偷偷使用默认模型”的 fallback。模型选择、凭证、重试、限流和提示词属于部署层，应由具体应用显式实现。

## 通用 CLI

查看一个领域可用的 schema：

```powershell
uv run rag-pipeline schema `
  --config domains/tomato.toml `
  --graph export/tomato_triples.tsv
```

为 corpus 和 QA 建立一个统一索引：

```powershell
uv run rag-pipeline build-index `
  --config domains/tomato.toml `
  --source "corpus=examples/tomato_corpus_demo.jsonl" `
  --source "qa=番茄.jsonl" `
  --index indexes/knowledge
```

执行查询计划：

```powershell
uv run rag-pipeline retrieve `
  --config domains/tomato.toml `
  --request examples/request_hybrid_blossom_end_rot.json `
  --graph export/tomato_triples.tsv `
  --vector-index indexes/knowledge `
  --source "corpus=examples/tomato_corpus_demo.jsonl" `
  --source "qa=番茄.jsonl"
```

`retrieve` 可以只配置图谱或只配置向量。某一路初始化/查询失败时，另一条路线仍可返回证据；非法查询计划、未知关系和领域契约错误不会被静默降级。

## Schema 与版本约定

| 对象 | 当前版本 | 说明 |
|---|---:|---|
| 项目包 | 5.0.0 | 通用框架架构版本 |
| 查询计划 | 3.0 | `SemanticRetrievalRequest` |
| 图谱兼容接口 | 2.0 | 旧 `TomatoAdapter.retrieve()` |
| 通用图谱结果 | `generic-1.0` | `GenericGraphAdapter.retrieve()` |
| 检索证据包 | 4.0 | `RetrievalPipeline.retrieve()` |
| 端到端结果 | 1.0 | `RAGPipeline.run()` |
| 向量索引格式 | 3 | knowledge manifest 含领域和任意来源 |
| 统一记录 schema | 2 | `KnowledgeRecord` 新字段结构 |

查询计划 3.0 的主要约束：

- `question` 非空、最多 2000 字符，在端到端流程中必须原样保留；
- `entities` 最多 32 个，mention 必须确实出现在原问题；
- `entity_type` 必须属于当前 `DomainSpec`；
- `graph_query.relation_groups/predicates` 必须来自当前图 schema；
- `direction` 只能是 `incoming/outgoing/both`；
- `max_hops` 只能是 1 或 2；
- `semantic_query` 只作为可选增强，不能替代原始问题；
- 未知字段、错误类型和错误版本全部拒绝。

检索证据包 4.0 包含：

- `status`：`evidence_found`、`mock_only` 或 `no_evidence`；
- `matched_entities` / `unmatched_entities`：实体回验结果；
- `evidence`：统一证据及来源、名次、原始分数和 metadata；
- `context`：完整记录预算后的安全上下文；
- `warnings`：安全状态码，不包含底层异常正文；
- `diagnostics`：两路耗时、版本、候选/采用数、限制状态；
- `diagnostics.vector.source_counts`：按实际 `source_kind` 动态统计，不再写死 corpus/QA。

## 融合算法说明

向量查询把原始问题和非重复的 `semantic_query` 放进一次 `encode_queries` 批次。每个文档取其对这些查询的最高余弦相似度，所有来源在一个精确 NumPy Top-K 中竞争。

图分数和向量相似度不可直接比较，因此框架只使用各路线内部名次计算：

```text
rrf_score = 1 / (rrf_k + source_rank)
```

随后依次执行：

1. 同一路按原生证据 ID 去重；
2. 应用 graph/vector 路由配额；
3. 按 RRF 排序，完全相同时 graph 优先、ID 保证稳定；
4. 应用最终证据条数限制；
5. 应用字符预算，超限证据整条跳过，不截断半条 JSON。

原检索分数仍返回用于解释，但不参与跨路线比较，也不能解释为答案正确率。

## 错误隔离与安全边界

- 图谱和向量查询异常相互隔离，失败路线清空部分结果；
- `warnings` 只暴露异常类型，不拼接可能含路径、凭证或数据内容的异常正文；
- 图谱实体链接失败不关闭 vector 路，原问题仍进入向量检索；
- 模拟证据保留 `is_mock=true`，只有模拟证据时返回 `mock_only`；
- 证据文本被明确标记为数据而非指令；
- 图路径不会被自动扩写为新的因果事实；
- 缺少条件的药剂、剂量、温度等数值不得被自动形成建议；
- `DomainSpec` 的回答策略只接受受支持的规则 ID，不接受任意提示文本；
- 自定义知识源不能混入其他领域记录。

这些约束降低提示注入、跨领域污染和静默错误风险，但不能代替调用方的鉴权、内容审核及高风险领域合规流程。

## 番茄项目兼容与迁移

以下接口继续保留：

- `TomatoAdapter` 及其 2.0 请求/响应行为；
- 不传 `domain_spec` 时，`HybridRetriever` 默认使用番茄配置；
- `demo.py` 的 `build-vector-index`、`hybrid` 及旧图谱演示命令；
- 原 corpus/QA 单源索引类，供已有调用方过渡；
- 请求计划仍为 3.0，检索响应仍为 4.0。

推荐迁移步骤：

1. 新代码从 `rag_pipeline` 导入公共 API；
2. 用 `get_tomato_spec()` 或 `DomainSpec.from_toml("domains/tomato.toml")` 载入配置；
3. 新流程使用 `GenericGraphAdapter` + `RetrievalPipeline`；
4. 保留旧 `TomatoAdapter` 只服务尚未迁移的调用方；
5. 使用新命令重建统一 knowledge index；
6. 对照原查询集做 graph-only、vector-only 和 hybrid 回归；

### 为什么必须重建旧索引

旧 knowledge index 的 format 为 2、record schema 为 1；新索引为 format 3、record schema 2，并新增领域身份、通用来源类型以及新的统一记录字段。加载器会主动拒绝旧索引，不能只手改 manifest。

此外，只要以下任意内容变化也必须重建：

- 原始源文件内容、大小或修改时间；
- 源文件集合或 `source_kind`；
- embedding 模型 ID、revision、维度或精度；
- query/document prefix、max length；
- encoder template version；
- source adapter template version；
- record schema version 或领域 ID。

`examples/tomato_corpus_demo.jsonl` 是明确标记的模拟语料，只适合联调，不能作为真实农业结论依据。

## 仓库测试

```powershell
uv run python -m unittest discover -v
uv run ruff check .
```

真实 BGE 冒烟测试默认跳过，避免普通单测下载/加载大型模型。模型已准备好后显式运行：

```powershell
$env:BGE_M3_INTEGRATION = "1"
uv run python -m unittest tests.test_bge_integration -v
```

当前自动化测试覆盖：

- 番茄旧接口行为；
- schema 3.0/4.0 契约；
- 图方向、过滤、别名与两跳限制；
- corpus+QA 全局 Top-K；
- 索引指纹和过期检测；
- 两路失败隔离、上下文预算和模拟状态；
- 非番茄领域完整检索；
- 自定义知识源插件；
- Planner/AnswerGenerator 边界；
- 通用 CLI 建库、schema 和检索。

## 文件职责

| 文件/目录 | 职责 |
|---|---|
| `rag_pipeline/__init__.py` | 推荐使用的稳定公共导入面 |
| `domain_config.py` | `DomainSpec`、图策略、检索策略及严格 TOML 解析 |
| `domains/tomato.toml` | 内置番茄领域插件配置 |
| `generic_graph.py` | 通用四列 TSV 图、实体匹配和受限遍历 |
| `pipeline_contracts.py` | Planner、AnswerGenerator、Graph/Vector Retriever 协议 |
| `pipeline.py` | `RetrievalPipeline` 与端到端 `RAGPipeline` |
| `semantic_request.py` | schema 3.0 请求、严格校验和实体候选回验 |
| `knowledge_adapter.py` | 统一记录、知识源插件、统一索引构建和检索 |
| `vector_index.py` | NumPy 精确余弦索引、持久化和 manifest 验证 |
| `embedding_encoder.py` | Encoder 协议、BGE-M3 和测试 Fake Encoder |
| `hybrid_retriever.py` | 两路隔离、去重、RRF、配额、预算和 schema 4.0 |
| `pipeline_cli.py` | 通用 `rag-pipeline` CLI |
| `tomato_adapter.py` | 番茄 2.0 兼容层 |
| `demo.py` | 原番茄 CLI 兼容入口 |
| `tests/test_pipeline.py` | 跨领域、插件、端到端与通用 CLI 测试 |

## 当前限制

- 框架没有内置真实 LLM provider；需要应用层实现 Planner 和 AnswerGenerator；
- 向量索引使用 NumPy 精确搜索，适合中小规模数据，大规模场景应实现其他 `VectorRetriever`；
- 当前没有 cross-encoder reranker、多向量字段或学习排序；
- 通用图只支持固定四列 TSV，不是完整图数据库查询语言；
- CLI 只注册内置 corpus/QA 插件，自定义插件使用 Python API；
- 索引构建目前不是在线热更新或原子切换，生产部署应先构建新目录再切换；
- `confidence` 和相似度均是诊断值，不是校准后的事实正确概率；
- 多条证据可能来自同一原始资料，不能自动解释为独立交叉验证。

以上边界是有意保留的：框架负责让检索流程可配置、确定、可追踪和可验证，而不是隐藏模型和基础设施选择。
