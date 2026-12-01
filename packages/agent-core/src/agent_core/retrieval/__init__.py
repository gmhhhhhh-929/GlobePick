"""可复用的稠密检索、专用精排与共享索引协议。"""
from .protocols import (embedding_space_key, validate_embedding_identity, validate_embedding_vectors,
                        validate_scores, validate_rerank_scores,
                        rerank_endpoint, rerank_request)
from .http import EmbeddingHTTPClient

__all__ = ['embedding_space_key', 'validate_embedding_identity', 'validate_embedding_vectors', 'validate_scores',
           'validate_rerank_scores', 'rerank_endpoint', 'rerank_request', 'EmbeddingHTTPClient']
