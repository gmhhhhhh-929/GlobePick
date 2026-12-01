"""商品向量身份：文本、服务、模型版本必须同时一致，才能复用。"""
from __future__ import annotations

import hashlib
import json
from urllib.parse import urlsplit, urlunsplit

from agent_core.retrieval import embedding_space_key
from app.domain.catalog.product import Product
from app.infrastructure.settings import Settings


def embedding_identity(settings: Settings) -> str:
    return embedding_space_key(settings.embedding_base_url, settings.embedding_model,
                               settings.embedding_dim, settings.embedding_version)


def product_embedding_payload(product: Product, model_key: str) -> dict[str, str]:
    text_hash = hashlib.sha256(product.searchable_text().encode()).hexdigest()
    return {'product_id': product.product_id, 'embedding_key': model_key,
            'text_hash': text_hash, 'embedding_schema': 'product-text-v1'}
