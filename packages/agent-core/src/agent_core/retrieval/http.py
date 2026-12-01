"""真实模型 HTTP 传输，调用计量由产品注入，不依赖任一产品包。"""
from __future__ import annotations

import httpx
import time
from .protocols import validate_embedding_identity, validate_embedding_vectors


class EmbeddingHTTPClient:
    def __init__(self, base_url: str, api_key: str, model: str, *, timeout_seconds: float = 15,
                 max_batch: int = 10, dimension: int | None = None, reject_zero: bool = True, usage_sink=None, version: str = ''):
        if max_batch < 1:
            raise ValueError('embedding 分批大小必须为正数')
        self._base_url, self._api_key, self._model = base_url.rstrip('/'), api_key, model
        self._timeout, self._max_batch = timeout_seconds, max_batch
        self._dimension, self._reject_zero = dimension, reject_zero
        self._usage_sink = usage_sink
        self._version = version

    async def embed(self, text: str) -> list[float]:
        return (await self.embed_batch([text]))[0]

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = []
        async with httpx.AsyncClient(timeout=self._timeout, follow_redirects=False) as client:
            for start in range(0, len(texts), self._max_batch):
                vectors.extend(await self._embed_chunk(client, texts[start:start + self._max_batch]))
        return vectors

    async def _embed_chunk(self, client, chunk: list[str]) -> list[list[float]]:
        started, usage, succeeded, identity = time.monotonic(), {}, False, {}
        try:
            response = await client.post(f'{self._base_url}/embeddings',
                headers=({'Authorization': f'Bearer {self._api_key}'} if self._api_key else {}),
                json={'model': self._model, 'input': chunk})
            # 失败 HTTP 响应也可能报告已发生的计费；先安全读取，再保留原状态错误。
            try:
                body = response.json()
            except ValueError:
                body = None
            usage = body.get('usage') or {} if isinstance(body, dict) else {}
            response.raise_for_status()
            if not response.content:
                raise RuntimeError(f'embedding 网关返回空 body（HTTP {response.status_code}，本批 {len(chunk)} 条）：请检查服务路由、模型权限及协议；也可调小 EMBEDDING_MAX_BATCH（当前 {self._max_batch}）')
            try:
                identity = validate_embedding_identity(body, self._model, self._version)
                vectors = validate_embedding_vectors(body, len(chunk), self._dimension, reject_zero=self._reject_zero)
            except ValueError as error:
                raise RuntimeError('embedding 响应异常：向量数量、索引、维度或数值不合法') from error
            succeeded = True
            return vectors
        finally:
            if self._usage_sink is not None:
                tokens = usage.get('prompt_tokens', usage.get('input_tokens')) if isinstance(usage, dict) else None
                self._usage_sink({'kind': 'embedding', 'model': self._model,
                    'input_tokens': tokens if type(tokens) is int and tokens >= 0 else None,
                    'output_tokens': None, 'elapsed_ms': (time.monotonic()-started)*1000,
                    'succeeded': succeeded, 'identity': identity})
