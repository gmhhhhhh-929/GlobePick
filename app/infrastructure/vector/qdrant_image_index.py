"""一个进程拥有本地图片索引；同进程 worker 更新，独立于现有文字库。"""
import asyncio
from pathlib import Path
import uuid

from qdrant_client import QdrantClient, models


class QdrantImageIndex:
    def __init__(self, path: Path, key: str, *, demo=False):
        self.key,self.demo = key,demo
        self.collection = ("globex_demo_images_" if demo else "globex_product_images_")+key[:16]
        self._client = QdrantClient(path=str(path))
        self._lock = asyncio.Lock()
        if not self._client.collection_exists(self.collection):
            self._client.create_collection(self.collection,vectors_config=models.VectorParams(size=768,distance=models.Distance.COSINE))

    @staticmethod
    def point_id(media_id):
        return str(uuid.uuid5(uuid.NAMESPACE_URL,"globex:product-image:"+media_id))

    async def upsert(self, record, vector):
        payload={k:record[k] for k in ("id","product_id","sku_id","canonical_id","kind","sha256","version")}
        payload["embedding_key"]=self.key
        async with self._lock:
            await asyncio.to_thread(self._client.upsert,self.collection,[models.PointStruct(id=self.point_id(record["id"]),vector=vector,payload=payload)],wait=True)

    async def remove(self, media_id):
        async with self._lock:
            await asyncio.to_thread(self._client.delete,self.collection,models.PointIdsList(points=[self.point_id(media_id)]),wait=True)

    async def search(self, vector, eligible, limit=80):
        if not eligible:
            return []
        condition=models.Filter(must=[models.FieldCondition(key="product_id",match=models.MatchAny(any=eligible)),
            models.FieldCondition(key="kind",match=models.MatchValue(value="illustration" if self.demo else "product_photo")),
            models.FieldCondition(key="embedding_key",match=models.MatchValue(value=self.key))])
        async with self._lock:
            result=await asyncio.to_thread(self._client.query_points,self.collection,query=vector,query_filter=condition,limit=limit)
        return [(p.score,p.payload) for p in result.points]

    async def count(self):
        async with self._lock:
            return (await asyncio.to_thread(self._client.count,self.collection,exact=True)).count

    async def close(self):
        async with self._lock:
            await asyncio.to_thread(self._client.close)
