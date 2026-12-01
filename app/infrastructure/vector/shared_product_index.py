"""Globex 共享索引端口；唯一所有者由显式 HTTP 服务持有，产品绝不再开同一文件锁。"""
from __future__ import annotations
import hashlib
import asyncio
from agent_core.retrieval.shared import SharedCatalogHTTPClient
from app.domain.catalog.ports.retrieval_ports import ProductVectorIndex, VectorHit


class SharedProductVectorIndex(ProductVectorIndex):
    required = True

    def __init__(self, settings, base_url):
        self.settings = settings
        self.client = SharedCatalogHTTPClient(base_url)
        self.embedding_key = ''
        self._manifest = None
        self._manifest_lock = asyncio.Lock()

    async def _ready(self):
        if self._manifest is not None:
            return self._manifest
        async with self._manifest_lock:
            if self._manifest is None:
                manifest = await self.client.manifest()
                identity = manifest.get('modelIdentity') or {}
                expected = {'model': self.settings.embedding_model, 'dimension': self.settings.embedding_dim,
                            'version': self.settings.embedding_version, 'endpoint': self.settings.embedding_base_url.rstrip('/')}
                if any(identity.get(key) != value for key, value in expected.items()):
                    raise ValueError('查询模型与共享商品向量的模型、权重版本、维度或服务地址不一致')
                self.embedding_key = manifest.get('sharedIndex', {}).get('embeddingKey', '')
                if not self.embedding_key:
                    raise ValueError('共享索引缺少模型身份')
                fingerprint = manifest.get('sourceFingerprint')
                if not isinstance(fingerprint, str) or not fingerprint:
                    raise ValueError('共享商品清单缺少目录指纹，不能固定查询快照')
                self.client.source_fingerprint = fingerprint
                self._manifest = manifest
        return self._manifest

    async def products_needing_embeddings(self, products):
        await self._ready()
        # 校验整个目录的 searchable_text，库存不进入商品向量文本。
        await self.client.request('/v1/catalog/vectors/verify', {'expectedSourceFingerprint': self.client.source_fingerprint, 'documents':[
            {'id': p.product_id, 'textHash': hashlib.sha256(p.searchable_text().encode()).hexdigest()} for p in products]})
        return []

    async def ensure_ready(self, vector_dim):
        await self._ready()
        if vector_dim != self._manifest['modelIdentity']['dimension']:
            raise ValueError('共享向量维度不匹配')

    async def upsert_products(self, products, embeddings):
        raise ValueError('共享索引由单一所有者维护；产品客户端只读，禁止创建第二份商品向量')

    async def search(self, embedding, top_n):
        return await self.search_filtered(embedding, top_n, product_ids=None)

    async def search_filtered(self, embedding, top_n, *, product_ids):
        await self._ready()
        result = await self.client.vector_query(embedding, top_n,
            embedding_key=self.embedding_key, product_ids=product_ids)
        return [VectorHit(product_id=row['productId'], score=row['score']) for row in result['items']]

    async def close(self):
        # 每次 HTTP 请求自行关闭连接；绝不关闭服务端唯一索引。
        pass
