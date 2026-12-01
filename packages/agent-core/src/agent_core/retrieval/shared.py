"""共享商品索引的只读 HTTP 协议；不打开或复制服务端向量目录。"""
from __future__ import annotations

import math
import re
from urllib.parse import urlsplit
import httpx


def safe_stage_receipts(values) -> list[dict]:
    """仅传输计数、状态和模型名；不透传服务原文、地址、请求或凭据。"""
    if not isinstance(values, list):
        return []
    receipts, seen = [], set()
    for value in values[:2]:
        if not isinstance(value, dict) or value.get('kind') not in ('embedding', 'rerank'):
            continue
        kind, model = value['kind'], value.get('model')
        if kind in seen or not isinstance(model, str) or not model or len(model) > 256:
            continue
        seen.add(kind)
        tokens, latency = value.get('inputTokens'), value.get('latencyMs')
        tokens = tokens if type(tokens) is int and tokens >= 0 else None
        latency = latency if type(latency) in (int, float) and math.isfinite(latency) and latency >= 0 else None
        receipt = {'kind': kind, 'model': model, 'inputTokens': tokens, 'outputTokens': None,
                   'latencyMs': latency, 'usageSource': 'provider' if tokens is not None else 'unknown',
                   'succeeded': value.get('succeeded') is True}
        for key in ('errorType', 'errorCode'):
            item = value.get(key)
            if isinstance(item, str) and re.fullmatch(r'[A-Za-z0-9_]{1,64}', item):
                receipt[key] = item
        receipts.append(receipt)
    return receipts


class SharedIndexError(RuntimeError):
    def __init__(self, message: str, *, receipts=None, failed_stage: str = 'response', code: str = 'SHARED_INDEX_ERROR'):
        super().__init__(message)
        self.stage_receipts = safe_stage_receipts(receipts)
        self.receipts = self.stage_receipts
        self.failed_stage = failed_stage if failed_stage in ('embedding', 'vector', 'fusion', 'rerank', 'response', 'transport') else 'response'
        self.code = code


class SharedCatalogHTTPClient:
    def __init__(self, base_url: str, *, source_fingerprint: str = '', timeout: float = 90):
        url = urlsplit(base_url)
        if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError('共享商品服务地址必须是无凭据的 HTTP(S) 地址')
        self.base_url, self.source_fingerprint, self.timeout = base_url.rstrip('/'), source_fingerprint, timeout

    async def request(self, path: str, body: dict | None = None) -> dict:
        try:
            async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=False) as client:
                response = await (client.get(f'{self.base_url}{path}') if body is None else
                                  client.post(f'{self.base_url}{path}', json=body))
        except httpx.HTTPError as error:
            raise SharedIndexError('共享商品服务传输失败，供应商执行状态未知',
                failed_stage='transport', code='SHARED_TRANSPORT_UNKNOWN') from error
        try:
            result = response.json()
        except ValueError as error:
            raise SharedIndexError('共享商品服务返回无效 JSON', code='SHARED_INVALID_JSON') from error
        if not response.is_success:
            detail = result.get('detail') if isinstance(result, dict) else None
            if isinstance(detail, dict) and detail.get('code') == 'SHARED_RETRIEVAL_FAILED':
                raise SharedIndexError('共享商品检索未完成，已保留实际阶段回执',
                    receipts=detail.get('stageReceipts'), failed_stage=detail.get('failedStage'),
                    code='SHARED_RETRIEVAL_FAILED')
            raise SharedIndexError(f'共享商品服务返回 HTTP {response.status_code}', code=f'HTTP_{response.status_code}')
        if not isinstance(result, dict):
            raise SharedIndexError('共享商品服务响应必须是对象')
        if self.source_fingerprint and result.get('sourceFingerprint') != self.source_fingerprint:
            raise SharedIndexError('共享索引与本地商品目录指纹不一致', receipts=result.get('modelRequests'))
        return result

    async def manifest(self) -> dict:
        return await self.request('/v1/catalog/manifest')

    async def search(self, query: str, limit: int = 8, page: int = 1) -> dict:
        result = await self.request('/v1/catalog/search', {'query': query, 'limit': limit, 'page': page,
                                     'expectedSourceFingerprint': self.source_fingerprint})
        if (result.get('mode') != 'HYBRID_RERANK' or not result.get('rerankProvenance', {}).get('applied')
                or not result.get('denseProvenance', {}).get('applied')):
            raise SharedIndexError('共享商品检索未完成向量召回与专用重排', receipts=result.get('modelRequests'))
        if not result.get('sharedIndex', {}).get('embeddingKey'):
            raise SharedIndexError('共享商品检索缺少向量身份', receipts=result.get('modelRequests'))
        return result

    async def vector_query(self, vector: list[float], limit: int, *, embedding_key: str,
                           product_ids: list[str] | None = None) -> dict:
        result = await self.request('/v1/catalog/vectors/query', {
            'vector': vector, 'limit': limit, 'embeddingKey': embedding_key,
            'productIds': product_ids, 'expectedSourceFingerprint': self.source_fingerprint})
        if result.get('sharedIndex', {}).get('embeddingKey') != embedding_key:
            raise SharedIndexError('共享向量空间身份不一致')
        for item in result.get('items', []):
            if (not isinstance(item, dict) or not isinstance(item.get('productId'), str)
                    or type(item.get('score')) not in (int, float) or not math.isfinite(item['score'])):
                raise SharedIndexError('共享向量召回结果无效')
        return result
