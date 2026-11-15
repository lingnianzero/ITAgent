"""Domain-neutral command-line interface for the reusable retrieval pipeline."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from domain_config import DomainSpec
from embedding_encoder import BgeM3EmbeddingEncoder
from generic_graph import GenericGraphAdapter
from knowledge_adapter import (
    DEFAULT_SOURCE_ADAPTERS,
    KnowledgeSourceAdapter,
    KnowledgeVectorRetriever,
    build_knowledge_index,
)
from pipeline import RetrievalPipeline
from semantic_request import SemanticRetrievalRequest


def _source_mapping(values: Sequence[str] | None, parser: argparse.ArgumentParser) -> dict[str, Path]:
    sources: dict[str, Path] = {}
    for value in values or ():
        if "=" not in value:
            parser.error("--source must use source_kind=path")
        kind, raw_path = value.split("=", 1)
        kind = kind.strip()
        if not kind or not raw_path.strip():
            parser.error("--source must use a non-empty source_kind and path")
        if kind in sources:
            parser.error(f"duplicate --source kind: {kind}")
        path = Path(raw_path).resolve()
        if not path.is_file():
            parser.error(f"source file does not exist: {path}")
        sources[kind] = path
    return sources


def _builtin_adapters(
    sources: dict[str, Path], parser: argparse.ArgumentParser,
) -> dict[str, KnowledgeSourceAdapter]:
    unsupported = set(sources) - set(DEFAULT_SOURCE_ADAPTERS)
    if unsupported:
        parser.error(
            "the CLI only includes built-in source adapters "
            f"{sorted(DEFAULT_SOURCE_ADAPTERS)}; use the Python API for {sorted(unsupported)}"
        )
    return {kind: DEFAULT_SOURCE_ADAPTERS[kind] for kind in sources}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="可配置、多领域的图谱 + 统一向量 RAG pipeline")
    commands = parser.add_subparsers(dest="command", required=True)

    schema = commands.add_parser("schema", help="输出领域、查询计划和可用图谱关系 schema")
    schema.add_argument("--config", type=Path, required=True, help="领域 TOML 配置")
    schema.add_argument("--graph", type=Path, help="四列 TSV 图谱；省略则 graph 为 null")

    build = commands.add_parser("build-index", help="为一个或多个知识源建立统一向量索引")
    build.add_argument("--config", type=Path, required=True, help="领域 TOML 配置")
    build.add_argument("--source", action="append", required=True, metavar="KIND=PATH")
    build.add_argument("--index", type=Path, required=True, help="索引输出目录")
    build.add_argument("--skip-invalid", action="store_true", help="跳过 QA 中的非法记录")

    retrieve = commands.add_parser("retrieve", help="执行 schema 3.0 查询计划并输出 schema 4.0 证据包")
    retrieve.add_argument("--config", type=Path, required=True, help="领域 TOML 配置")
    retrieve.add_argument("--request", type=Path, required=True, help="查询计划 JSON 文件")
    retrieve.add_argument("--graph", type=Path, help="四列 TSV 图谱")
    retrieve.add_argument("--vector-index", type=Path, help="统一向量索引目录")
    retrieve.add_argument("--source", action="append", metavar="KIND=PATH")
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        spec = DomainSpec.from_toml(args.config)
        if args.command == "schema":
            graph = GenericGraphAdapter(args.graph, spec) if args.graph is not None else None
            print(json.dumps(RetrievalPipeline(spec, graph=graph).get_schema(), ensure_ascii=False, indent=2))
            return

        sources = _source_mapping(args.source, parser)
        adapters = _builtin_adapters(sources, parser)
        if args.command == "build-index":
            encoder = BgeM3EmbeddingEncoder()
            index, issues = build_knowledge_index(
                args.index,
                encoder=encoder,
                sources=sources,
                adapters=adapters,
                domain=spec.domain_id,
                on_error="skip" if args.skip_invalid else "raise",
            )
            print(json.dumps({
                "domain": spec.domain_id,
                "manifest": index.manifest,
                "skipped_records": len(issues),
            }, ensure_ascii=False, indent=2))
            return

        if bool(args.vector_index) != bool(sources):
            parser.error("--vector-index and at least one --source must be provided together")
        request = SemanticRetrievalRequest.from_json(args.request.read_text(encoding="utf-8-sig"))
        route_errors: dict[str, str] = {}
        graph = None
        if args.graph is not None:
            try:
                graph = GenericGraphAdapter(args.graph, spec)
            except Exception as exc:
                route_errors["graph"] = type(exc).__name__
                graph = None
            else:
                request.validate_graph_schema(graph.get_schema())
        vector = None
        if args.vector_index is not None:
            try:
                encoder = BgeM3EmbeddingEncoder()
                vector = KnowledgeVectorRetriever.load_sources(
                    args.vector_index,
                    encoder=encoder,
                    sources=sources,
                    adapters=adapters,
                    domain=spec.domain_id,
                )
            except Exception as exc:
                route_errors["vector"] = type(exc).__name__
        result = RetrievalPipeline(
            spec,
            graph=graph,
            vector=vector,
            route_errors=route_errors,
        ).retrieve(request)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, TypeError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
