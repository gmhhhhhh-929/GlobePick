# -*- coding: utf-8 -*-
"""Globex Embedding 端口适配器；公共传输与校验实现在可编辑 agent-core。"""
from __future__ import annotations

import os
import httpx  # 保留既有依赖注入/测试入口；与公共客户端使用同一 httpx 模块。
from agent_core.retrieval import EmbeddingHTTPClient
from app.domain.catalog.ports.retrieval_ports import EmbeddingClient
from app.infrastructure.settings import Settings
from app.infrastructure.context_usage import context_call_kind, record_context_usage


def _record_usage(sample):
    token = context_call_kind.set('embedding')
    try:
        record_context_usage(sample['input_tokens'], None, sample['elapsed_ms'])
    finally:
        context_call_kind.reset(token)


_MAX_BATCH = int(os.getenv('EMBEDDING_MAX_BATCH', '10'))


class OpenAIEmbeddingClient(EmbeddingHTTPClient, EmbeddingClient):
    def __init__(self, settings: Settings, timeout_seconds: float = 15.0) -> None:
        super().__init__(settings.embedding_base_url, settings.embedding_api_key,
                         settings.embedding_model, timeout_seconds=timeout_seconds,
                         max_batch=_MAX_BATCH, reject_zero=False, usage_sink=_record_usage, version=getattr(settings, 'embedding_version', ''))
