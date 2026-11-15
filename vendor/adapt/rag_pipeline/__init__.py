"""Public API for the reusable multi-domain RAG pipeline."""

from domain_config import DomainSpec, GraphPolicy, RetrievalPolicy
from embedding_encoder import BgeM3Config, BgeM3EmbeddingEncoder, EmbeddingEncoder
from generic_graph import EntityMatcher, GenericGraphAdapter, GraphEdge, GraphStore
from hybrid_retriever import HybridRetrievalConfig
from knowledge_adapter import (
    CorpusSourceAdapter,
    KnowledgeHit,
    KnowledgeRecord,
    KnowledgeSourceAdapter,
    KnowledgeVectorRetriever,
    QASourceAdapter,
    build_knowledge_index,
)
from pipeline import PIPELINE_SCHEMA_VERSION, PipelineResult, RAGPipeline, RetrievalPipeline
from pipeline_contracts import AnswerGenerator, GraphRetriever, QueryPlanner, VectorRetriever
from semantic_request import EntityCandidate, GraphQuery, SemanticRetrievalRequest

__all__ = [
    "AnswerGenerator",
    "BgeM3Config",
    "BgeM3EmbeddingEncoder",
    "CorpusSourceAdapter",
    "DomainSpec",
    "EmbeddingEncoder",
    "EntityCandidate",
    "EntityMatcher",
    "GenericGraphAdapter",
    "GraphEdge",
    "GraphPolicy",
    "GraphQuery",
    "GraphRetriever",
    "GraphStore",
    "HybridRetrievalConfig",
    "KnowledgeHit",
    "KnowledgeRecord",
    "KnowledgeSourceAdapter",
    "KnowledgeVectorRetriever",
    "PIPELINE_SCHEMA_VERSION",
    "PipelineResult",
    "QASourceAdapter",
    "QueryPlanner",
    "RAGPipeline",
    "RetrievalPipeline",
    "RetrievalPolicy",
    "SemanticRetrievalRequest",
    "VectorRetriever",
    "build_knowledge_index",
]
