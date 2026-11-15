"""结构化请求的命令行演示；不做自然语言意图识别。"""

import argparse
import json
import sys
from pathlib import Path

from corpus_adapter import LocalCorpusRetriever, build_corpus_index
from embedding_encoder import BgeM3EmbeddingEncoder
from hybrid_retriever import HybridRetrievalConfig, HybridRetriever
from knowledge_adapter import KnowledgeVectorRetriever, build_vector_index
from qa_adapter import build_qa_index
from semantic_request import SemanticRetrievalRequest
from tomato_adapter import TomatoAdapter


def main() -> None:
    parser = argparse.ArgumentParser(description="执行模型端给出的番茄结构化检索请求")
    entry = parser.add_mutually_exclusive_group()
    entry.add_argument("--request-file", type=Path, help="读取模型端输出格式的 JSON 请求文件")
    entry.add_argument("--keywords", nargs="+", help="实体关键词列表")
    entry.add_argument("--schema", action="store_true", help="打印当前图谱支持的字段与关系清单")
    parser.add_argument("--groups", nargs="+", help="关系分组，如 CAUSE CONTROL")
    parser.add_argument("--predicates", nargs="+", help="具体关系，如 缺乏营养元素")
    parser.add_argument("--direction", choices=["both", "incoming", "outgoing"])
    parser.add_argument("--max-hops", type=int, choices=[1, 2])
    parser.add_argument("--match-mode", choices=["exact", "contains"])
    parser.add_argument("--corpus-query", help="明确指定的语料检索词")
    parser.add_argument("--question", help="只记录原始问题，不参与检索")
    parser.add_argument("--mock-corpus", action="store_true", help="显式加载接口测试用模拟语料")
    parser.add_argument("--json", action="store_true", help="输出完整 JSON 知识包")
    args = parser.parse_args()
    fields = {"relation_groups": args.groups, "predicates": args.predicates,
              "direction": args.direction, "max_hops": args.max_hops,
              "match_mode": args.match_mode, "corpus_query": args.corpus_query,
              "question": args.question}
    if (args.request_file or args.schema) and any(value is not None for value in fields.values()):
        parser.error("--request-file / --schema 不能混用查询字段参数")
    corpus = None
    if args.mock_corpus:
        path = Path(__file__).resolve().parent / "tests" / "fixtures" / "mock_corpus.jsonl"
        corpus = LocalCorpusRetriever.from_jsonl(path)
    adapter = TomatoAdapter(corpus=corpus)
    if args.schema:
        print(json.dumps(adapter.get_schema(), ensure_ascii=False, indent=2))
        return
    try:
        if args.request_file:
            request = json.loads(args.request_file.read_text(encoding="utf-8-sig"))
        else:
            if args.keywords is None and all(value is None for value in fields.values()):
                request = {"keywords": ["脐腐病"], "relation_groups": ["CAUSE"], "direction": "outgoing"}
            else:
                request = {"keywords": args.keywords or [],
                           **{key: value for key, value in fields.items() if value is not None}}
        result = adapter.retrieve(request)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"状态: {result['status']}")
        print("匹配实体: " + "、".join(item["entity"] for item in result["matched_entities"]))
        print(result["context"])
        print("检索说明:")
        for warning in result["warnings"]:
            print("- " + warning)


def hybrid_cli(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(description="建立向量索引或执行图谱、统一向量两路检索")
    commands = parser.add_subparsers(dest="command", required=True)
    vector_build = commands.add_parser("build-vector-index", help="合并语料和 QA，建立统一向量索引")
    vector_build.add_argument("--corpus-source", type=Path)
    vector_build.add_argument("--qa-source", type=Path)
    vector_build.add_argument("--index", type=Path, required=True)
    vector_build.add_argument("--skip-invalid", action="store_true")
    corpus_build = commands.add_parser("build-corpus-index", help="显式建立 corpus 向量索引")
    corpus_build.add_argument("--source", type=Path, required=True)
    corpus_build.add_argument("--index", type=Path, required=True)
    qa_build = commands.add_parser("build-qa-index", help="显式建立 QA 向量索引")
    qa_build.add_argument("--source", type=Path, required=True)
    qa_build.add_argument("--index", type=Path, required=True)
    qa_build.add_argument("--skip-invalid", action="store_true")
    hybrid = commands.add_parser("hybrid", help="用 schema 3.0 查询计划执行混合召回")
    hybrid.add_argument("--request-file", type=Path, required=True)
    hybrid.add_argument("--vector-index", type=Path)
    hybrid.add_argument("--corpus-source", type=Path)
    hybrid.add_argument("--qa-source", type=Path)
    hybrid.add_argument("--no-graph", action="store_true")
    hybrid.add_argument("--context-chars", type=int, default=8000)
    args = parser.parse_args(argv)
    try:
        if args.command in {"build-vector-index", "hybrid"} and args.corpus_source and args.qa_source:
            if args.corpus_source.resolve() == args.qa_source.resolve():
                parser.error("--corpus-source 与 --qa-source 必须是不同的文件")
        if args.command == "build-vector-index":
            if not args.corpus_source and not args.qa_source:
                parser.error("至少提供 --corpus-source 或 --qa-source")
            for source in (args.corpus_source, args.qa_source):
                if source is not None and not source.is_file():
                    parser.error(f"来源文件不存在: {source}")
            encoder = BgeM3EmbeddingEncoder()
            index, issues = build_vector_index(
                args.index, encoder=encoder,
                corpus_source=args.corpus_source, qa_source=args.qa_source,
                on_error="skip" if args.skip_invalid else "raise",
            )
            print(json.dumps(
                {"manifest": index.manifest, "skipped_records": len(issues)},
                ensure_ascii=False, indent=2,
            ))
            return
        if args.command == "build-corpus-index":
            encoder = BgeM3EmbeddingEncoder()
            index = build_corpus_index(args.source, args.index, encoder=encoder)
            print(json.dumps(index.manifest, ensure_ascii=False, indent=2))
            return
        if args.command == "build-qa-index":
            encoder = BgeM3EmbeddingEncoder()
            index, issues = build_qa_index(
                args.source, args.index, encoder=encoder,
                on_error="skip" if args.skip_invalid else "raise",
            )
            print(json.dumps(
                {"manifest": index.manifest, "skipped_records": len(issues)},
                ensure_ascii=False,
                indent=2,
            ))
            return
        if bool(args.vector_index) != bool(args.corpus_source or args.qa_source):
            parser.error("--vector-index 必须与至少一个 --corpus-source / --qa-source 一起提供")
        request = SemanticRetrievalRequest.from_value(
            json.loads(args.request_file.read_text(encoding="utf-8-sig"))
        )
        config = HybridRetrievalConfig(
            enable_graph=not args.no_graph,
            enable_vector=args.vector_index is not None,
            max_context_chars=args.context_chars,
        )
        route_errors: dict[str, str] = {}
        graph = None
        graph_schema = None
        if not args.no_graph:
            try:
                graph = TomatoAdapter()
                graph_schema = graph.get_schema()
            except Exception as exc:
                graph = None
                route_errors["graph"] = type(exc).__name__
        if graph_schema is not None:
            request.validate_graph_schema(graph_schema)
        vector = None
        if args.vector_index is not None:
            try:
                encoder = BgeM3EmbeddingEncoder()
                vector = KnowledgeVectorRetriever.load(
                    args.vector_index, encoder=encoder,
                    corpus_source=args.corpus_source, qa_source=args.qa_source,
                )
            except Exception as exc:
                route_errors["vector"] = type(exc).__name__
        retriever = HybridRetriever(
            graph=graph, vector=vector, config=config, route_errors=route_errors,
        )
        print(json.dumps(retriever.retrieve(request), ensure_ascii=False, indent=2))
    except (ValueError, TypeError, OSError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in {
        "build-vector-index", "build-corpus-index", "build-qa-index", "hybrid",
    }:
        hybrid_cli(sys.argv[1:])
    else:
        main()
