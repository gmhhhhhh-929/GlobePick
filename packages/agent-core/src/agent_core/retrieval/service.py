"""通用共享向量所有者；产品传入文本与展示字段，底座不导入产品包。"""
import asyncio
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import dataclass
import hashlib
import math
from pathlib import Path
import re
import time
import uuid
import httpx
from .protocols import validate_embedding_identity, validate_embedding_vectors, validate_rerank_scores, rerank_request
from .shared import safe_stage_receipts
from .runtime import runtime_metadata

_IMPLEMENTATION_RUNTIME = runtime_metadata(__file__)

class SharedRetrievalError(RuntimeError):
    """仅暴露实际发生的安全阶段回执，不携带供应商响应正文。"""
    def __init__(self, failed_stage: str, receipts):
        super().__init__('共享商品完整检索失败；实际发生的模型阶段回执已保留')
        self.failed_stage = failed_stage
        self.stage_receipts = safe_stage_receipts(receipts)
        self.receipts = self.stage_receipts

    def detail(self):
        return {'code': 'SHARED_RETRIEVAL_FAILED', 'message': '完整检索失败，未回退 BM25',
                'failedStage': self.failed_stage, 'stageReceipts': self.stage_receipts}


@dataclass(frozen=True)
class IndexedDocument:
    id: str
    text: str
    payload: dict

def terms(text):
    words = re.findall(r'[a-z0-9]+(?:[-_.][a-z0-9]+)*', text.casefold())
    for part in re.findall(r'[\u3400-\u9fff\u3040-\u30ff]+', text):
        words.extend(part[i:i+2] for i in range(len(part)-1))
        if len(part) == 1: words.append(part)
    return words

class SharedVectorOwner:
    def __init__(self, *, index_dir: Path, collection: str, documents: list[IndexedDocument], source_fingerprint: str,
                 embedding_key: str, dimension: int, embedding_model: str, embedding_version: str,
                 model_base_url: str, reranker_model: str, point_namespace: str = 'globex/product/', api_key: str = ''):
        from qdrant_client import AsyncQdrantClient
        self.index_dir, self.collection = Path(index_dir), collection
        self.documents, self.by_id = documents, {d.id:d for d in documents}
        self.source_fingerprint, self.embedding_key = source_fingerprint, embedding_key
        self.dimension, self.embedding_model, self.embedding_version = dimension, embedding_model, embedding_version
        self.model_base_url, self.reranker_model = model_base_url.rstrip('/'), reranker_model
        self.api_key, self.point_namespace = api_key, point_namespace
        self.client = AsyncQdrantClient(path=str(index_dir))
        self.lock, self.ready, self.reused_count = asyncio.Lock(), False, 0
        self.tokens = [Counter(terms(d.text)) for d in documents]
        self.average = sum(sum(t.values()) for t in self.tokens)/max(1,len(documents))
        self.df = Counter(term for tokens in self.tokens for term in tokens)

    def point_id(self, id):
        return str(uuid.uuid5(uuid.NAMESPACE_URL, self.point_namespace+id))

    def expected_payload(self, doc):
        return {'product_id':doc.id,'embedding_key':self.embedding_key,
                'text_hash':hashlib.sha256(doc.text.encode()).hexdigest(),'embedding_schema':'product-text-v1'}

    async def missing_documents(self):
        if not await self.client.collection_exists(self.collection): return self.documents
        existing = {}
        for start in range(0,len(self.documents),256):
            points = await self.client.retrieve(self.collection, ids=[self.point_id(d.id) for d in self.documents[start:start+256]], with_payload=True,with_vectors=False)
            existing.update({str(p.id):p.payload or {} for p in points})
        return [d for d in self.documents if any(existing.get(self.point_id(d.id),{}).get(k)!=v for k,v in self.expected_payload(d).items())]

    async def initialize(self, *, build: bool = False):
        from qdrant_client.models import Distance, VectorParams, PointStruct
        exists = await self.client.collection_exists(self.collection)
        if not exists and not build: raise ValueError('共享向量集合不存在；reuse-only 禁止创建替代索引')
        if exists:
            config = (await self.client.get_collection(self.collection)).config.params.vectors
            if not isinstance(config,VectorParams) or config.size!=self.dimension or config.distance!=Distance.COSINE:
                raise ValueError('共享向量维度或距离不匹配，禁止覆盖旧集合')
        pending = await self.missing_documents()
        self.reused_count = len(self.documents)-len(pending)
        if pending and not build: raise ValueError(f'共享向量身份或文本指纹未通过：{len(pending)} 条；禁止退到 BM25')
        if not exists: await self.client.create_collection(self.collection,vectors_config=VectorParams(size=self.dimension,distance=Distance.COSINE))
        for start in range(0,len(pending),10):
            batch = pending[start:start+10]
            body,_ = await self.model_request('embedding',{'model':self.embedding_model,'input':[d.text for d in batch]})
            vectors = validate_embedding_vectors(body,len(batch),self.dimension)
            await self.client.upsert(self.collection,points=[PointStruct(id=self.point_id(d.id),vector=v,payload=self.expected_payload(d)) for d,v in zip(batch,vectors)],wait=True)
        self.ready = True

    async def close(self): await self.client.close()

    def manifest(self):
        return {'schema':'agent-core.shared-catalog/1','ready':self.ready,'sourceFingerprint':self.source_fingerprint,
                'runtime': dict(_IMPLEMENTATION_RUNTIME),
                'modelIdentity':{'model':self.embedding_model,'version':self.embedding_version,'dimension':self.dimension,'endpoint':self.model_base_url},
                'sharedIndex':{'collection':self.collection,'embeddingKey':self.embedding_key,'storageIdentity':hashlib.sha256(str(self.index_dir.resolve()).encode()).hexdigest(),
                               'documentCount':len(self.documents),'reusedCount':self.reused_count,'readOnly':True,'singleOwner':True}}

    async def model_request(self, kind, payload):
        endpoint = 'embeddings' if kind == 'embedding' else 'rerank'
        started = time.monotonic()
        receipt = {'kind': kind, 'model': payload['model'], 'inputTokens': None, 'outputTokens': None,
                   'latencyMs': None, 'usageSource': 'unknown', 'succeeded': False}
        response = None
        try:
            async with httpx.AsyncClient(timeout=120, follow_redirects=False) as client:
                response = await client.post(f'{self.model_base_url}/{endpoint}',
                    headers=({'Authorization': f'Bearer {self.api_key}'} if self.api_key else {}), json=payload)
                # 即使 HTTP 失败，也先保留供应商已明确报告的消耗。
                try:
                    body = response.json()
                except ValueError:
                    body = None
                usage = body.get('usage') if isinstance(body, dict) else None
                if isinstance(usage, dict):
                    tokens = usage.get('prompt_tokens', usage.get('input_tokens'))
                    if type(tokens) is int and tokens >= 0:
                        receipt.update(inputTokens=tokens, usageSource='provider')
                response.raise_for_status()
            if kind == 'embedding':
                observed = validate_embedding_identity(body, payload['model'], self.embedding_version)
                if not observed['modelObserved']:
                    raise ValueError('共享模型服务缺少显式模型身份')
                validate_embedding_vectors(body, len(payload['input']), self.dimension)
            else:
                if not isinstance(body, dict) or body.get('model') != payload['model']:
                    raise ValueError('专用重排模型身份不一致')
                validate_rerank_scores(body, len(payload['documents']))
            receipt.update(succeeded=True, latencyMs=round((time.monotonic()-started)*1000, 2))
            return body, receipt
        except Exception as error:
            code = f'HTTP_{response.status_code}' if response is not None and not response.is_success else (
                'INVALID_EMBEDDING' if kind == 'embedding' else 'INVALID_RERANK')
            if response is None:
                code = 'MODEL_TRANSPORT_UNKNOWN'
            receipt.update(latencyMs=round((time.monotonic()-started)*1000, 2),
                           errorType=type(error).__name__, errorCode=code)
            raise SharedRetrievalError(kind, [receipt]) from error

    def lexical_rank(self,query,limit):
        scored = []
        for doc,tokens in zip(self.documents,self.tokens):
            score,length = 0.,sum(tokens.values())
            for term in set(terms(query)):
                f = tokens[term]
                if f: score += math.log(1+(len(self.documents)-self.df[term]+.5)/(self.df[term]+.5))*f*2.2/(f+1.2*(.25+.75*length/max(1,self.average)))
            if score>0: scored.append((score,doc.id))
        return sorted(scored,key=lambda r:(-r[0],r[1]))[:limit]

    async def vector_query(self,vector,limit,product_ids=None):
        from qdrant_client.models import Filter,FieldCondition,MatchValue,HasIdCondition
        validate_embedding_vectors({'data':[{'index':0,'embedding':vector}]},1,self.dimension)
        if product_ids==[]: return []
        must = [FieldCondition(key='embedding_key',match=MatchValue(value=self.embedding_key))]
        if product_ids is not None: must.append(HasIdCondition(has_id=[self.point_id(id) for id in product_ids]))
        result = await self.client.query_points(self.collection,query=vector,limit=limit,query_filter=Filter(must=must),with_payload=True)
        items = []
        for p in result.points:
            payload = p.payload or {}
            doc = self.by_id.get(payload.get('product_id'))
            if doc is None or any(payload.get(k)!=v for k,v in self.expected_payload(doc).items()): raise ValueError('召回文本指纹失效')
            items.append({'productId':doc.id,'score':float(p.score),'textHash':payload['text_hash']})
        return items

    async def search(self, query, limit=8, page=1):
        receipts, stage = [], 'embedding'
        async with self.lock:
            try:
                body,emb_usage = await self.model_request('embedding',{'model':self.embedding_model,'input':[query]})
                receipts.append(emb_usage)
                stage = 'vector'
                vector = validate_embedding_vectors(body,1,self.dimension)[0]
                count = min(64,max(32,limit*page))
                dense,lexical = await self.vector_query(vector,count),self.lexical_rank(query,count)
                stage = 'fusion'
                fusion = {}
                for ranking in ([i['productId'] for i in dense],[id for _,id in lexical]):
                    for rank,id in enumerate(ranking,1): fusion[id]=fusion.get(id,0)+1/(60+rank)
                ids = sorted(fusion,key=lambda id:(-fusion[id],id))[:64]
                unique = list(dict.fromkeys(self.by_id[id].text for id in ids))
                stage = 'rerank'
                body,rank_usage = await self.model_request('rerank',rerank_request(self.reranker_model,query,unique))
                receipts.append(rank_usage)
                scores = dict(zip(unique,validate_rerank_scores(body,len(unique))))
                ids.sort(key=lambda id:(-scores[self.by_id[id].text],-fusion[id],id))
                ds = {i['productId']:i['score'] for i in dense}
                return {**self.manifest(),'mode':'HYBRID_RERANK','total':len(ids),'page':page,'size':limit,
                        'items':[{**self.by_id[id].payload,'productId':id,'denseScore':ds.get(id),'fusionScore':fusion[id],'rerankScore':scores[self.by_id[id].text],
                                  'textHash':hashlib.sha256(self.by_id[id].text.encode()).hexdigest()} for id in ids[(page-1)*limit:page*limit]],
                        'denseProvenance':{'applied':True,'candidates':len(dense),**emb_usage},'rerankProvenance':{'applied':True,'candidates':len(ids),**rank_usage},
                        'modelRequests':[emb_usage,rank_usage],'actualModelCalls':2}

            except SharedRetrievalError as error:
                raise SharedRetrievalError(error.failed_stage, receipts + error.stage_receipts) from error
            except Exception as error:
                raise SharedRetrievalError(stage, receipts) from error

def create_app(owner: SharedVectorOwner, *, build: bool=False):
    from fastapi import FastAPI,HTTPException
    from pydantic import BaseModel,Field,ConfigDict
    class SearchRequest(BaseModel):
        model_config = ConfigDict(extra='forbid')
        query: str = Field(min_length=1,max_length=1024)
        limit: int = Field(default=8,ge=1,le=32)
        page: int = Field(default=1,ge=1,le=8)
        expectedSourceFingerprint: str = ''
    class VectorRequest(BaseModel):
        model_config = ConfigDict(extra='forbid')
        vector: list[float] = Field(min_length=1,max_length=8192)
        limit: int = Field(default=32,ge=1,le=256)
        embeddingKey: str
        productIds: list[str]|None = None
        expectedSourceFingerprint: str = ''
    class VerifyRequest(BaseModel):
        model_config = ConfigDict(extra='forbid')
        documents: list[dict] = Field(max_length=10000)
        expectedSourceFingerprint: str = ''
    @asynccontextmanager
    async def lifespan(app):
        await owner.initialize(build=build)
        try: yield
        finally: await owner.close()
    app = FastAPI(title='Agent Core 共享商品向量所有者',lifespan=lifespan)
    def source(expected):
        if expected and expected!=owner.source_fingerprint: raise HTTPException(409,'本地目录与共享索引指纹不一致')
    @app.get('/health')
    @app.get('/v1/catalog/manifest')
    async def manifest(): return owner.manifest()
    @app.post('/v1/catalog/search')
    async def search(req:SearchRequest):
        source(req.expectedSourceFingerprint)
        try: return await owner.search(req.query,req.limit,req.page)
        except SharedRetrievalError as error:
            raise HTTPException(503, error.detail()) from error
    @app.post('/v1/catalog/vectors/query')
    async def query(req:VectorRequest):
        source(req.expectedSourceFingerprint)
        if req.embeddingKey!=owner.embedding_key: raise HTTPException(409,'向量模型空间不一致')
        return {**owner.manifest(),'items':await owner.vector_query(req.vector,req.limit,req.productIds)}
    @app.post('/v1/catalog/vectors/verify')
    async def verify(req:VerifyRequest):
        source(req.expectedSourceFingerprint)
        if any(r.get('id') not in owner.by_id or hashlib.sha256(owner.by_id[r['id']].text.encode()).hexdigest()!=r.get('textHash') for r in req.documents):
            raise HTTPException(409,'商品文本指纹与共享索引不一致')
        return {**owner.manifest(),'verified':len(req.documents)}
    return app
