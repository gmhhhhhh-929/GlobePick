"""单所有者必须验证全部文本指纹，不能把旧未知向量冒充复用。"""
import pytest
from agent_core.retrieval.service import IndexedDocument, SharedVectorOwner


@pytest.mark.asyncio
async def test_reuse_only_does_not_create_missing_collection(tmp_path):
    owner = SharedVectorOwner(index_dir=tmp_path/'vectors', collection='products',
        documents=[IndexedDocument('one', '背包', {'id': 'one', 'name': '背包'})],
        source_fingerprint='catalog', embedding_key='space', dimension=2,
        embedding_model='embed', embedding_version='v1', model_base_url='http://localhost', reranker_model='rank')
    try:
        with pytest.raises(ValueError, match='不存在'):
            await owner.initialize()
        assert not await owner.client.collection_exists('products')
    finally:
        await owner.close()


@pytest.mark.asyncio
async def test_existing_vectors_are_reused_and_changed_text_is_rejected(tmp_path):
    from qdrant_client.models import Distance, VectorParams, PointStruct
    owner = SharedVectorOwner(index_dir=tmp_path/'vectors', collection='products',
        documents=[IndexedDocument('one', '背包', {'id':'one'})], source_fingerprint='catalog',
        embedding_key='space', dimension=2, embedding_model='embed', embedding_version='v1',
        model_base_url='http://localhost', reranker_model='rank')
    try:
        await owner.client.create_collection('products',vectors_config=VectorParams(size=2,distance=Distance.COSINE))
        await owner.client.upsert('products',points=[PointStruct(id=owner.point_id('one'),vector=[1.,0.],payload=owner.expected_payload(owner.documents[0]))],wait=True)
        await owner.initialize()
        assert owner.manifest()['sharedIndex']['reusedCount']==1
        assert (await owner.vector_query([1.,0.],1))[0]['productId']=='one'
        owner.documents = [IndexedDocument('one','变更的文本',{'id':'one'})]
        owner.by_id = {d.id:d for d in owner.documents}
        with pytest.raises(ValueError,match='指纹'):
            await owner.initialize()
    finally:
        await owner.close()


@pytest.mark.asyncio
async def test_local_directory_has_exactly_one_owner(tmp_path):
    kwargs = dict(index_dir=tmp_path/'vectors',collection='products',documents=[],source_fingerprint='catalog',embedding_key='space',dimension=2,embedding_model='embed',embedding_version='v1',model_base_url='http://localhost',reranker_model='rank')
    owner = SharedVectorOwner(**kwargs)
    try:
        with pytest.raises(RuntimeError,match='already accessed'):
            SharedVectorOwner(**kwargs)
    finally:
        await owner.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure_kind',['http','http_known','invalid_embedding','invalid_rerank','local_vector'])
async def test_pipeline_failure_returns_actual_stage_receipts(tmp_path,monkeypatch,failure_kind):
    import httpx
    from agent_core.retrieval.service import SharedRetrievalError
    owner = SharedVectorOwner(index_dir=tmp_path/'vectors',collection='products',
        documents=[IndexedDocument('one','背包',{'id':'one'})],source_fingerprint='catalog',embedding_key='space',dimension=2,
        embedding_model='embed',embedding_version='v1',model_base_url='http://localhost/v1',reranker_model='rank')
    seen=[]
    def handler(request):
        stage='embedding' if str(request.url).endswith('embeddings') else 'rerank'
        seen.append(stage)
        if stage=='embedding':
            return httpx.Response(200,json={'model':'embed','model_version':'v1','usage':{'prompt_tokens':7},
                'data':[{'index':0,'embedding':[1.0] if failure_kind=='invalid_embedding' else [1.0,0.2]}]})
        if failure_kind.startswith('http'):
            body={'error':'private upstream body'}
            if failure_kind=='http_known':body['usage']={'input_tokens':23}
            return httpx.Response(503,json=body)
        return httpx.Response(200,json={'model':'rank','usage':{'input_tokens':21},'results':[]})
    real=httpx.AsyncClient
    def factory(**kwargs):
        kwargs['transport']=httpx.MockTransport(handler)
        return real(**kwargs)
    monkeypatch.setattr(httpx,'AsyncClient',factory)
    async def vector_query(*args,**kwargs):
        if failure_kind=='local_vector':raise RuntimeError('private local storage detail')
        return [{'productId':'one','score':.5,'textHash':'hash'}]
    monkeypatch.setattr(owner,'vector_query',vector_query)
    try:
        with pytest.raises(SharedRetrievalError) as failure:
            await owner.search('背包')
        rows=failure.value.stage_receipts
        assert len(rows)==len(seen)
        assert rows[0]['inputTokens']==7
        if failure_kind=='invalid_embedding':
            assert seen==['embedding'] and rows[0]['succeeded'] is False
        elif failure_kind=='local_vector':
            assert seen==['embedding'] and rows[0]['succeeded'] is True
            assert failure.value.failed_stage=='vector'
        else:
            assert seen==['embedding','rerank'] and rows[0]['succeeded'] is True
            assert rows[1]['succeeded'] is False
            assert rows[1]['inputTokens']==({'http':None,'http_known':23}.get(failure_kind,21))
        assert 'private upstream body' not in str(failure.value)
    finally:
        await owner.close()


def test_http_error_envelope_returns_receipts_without_upstream_text():
    from fastapi.testclient import TestClient
    from agent_core.retrieval.service import SharedRetrievalError,create_app
    receipt={'kind':'embedding','model':'embed','inputTokens':7,'outputTokens':None,'latencyMs':1.,'usageSource':'provider','succeeded':True}
    class Owner:
        source_fingerprint='catalog'
        async def initialize(self,**kwargs):pass
        async def close(self):pass
        async def search(self,*args,**kwargs):
            raise SharedRetrievalError('vector',[{**receipt,'raw_body':'private upstream text','headers':{'Authorization':'secret'}}])
    with TestClient(create_app(Owner())) as client:
        response=client.post('/v1/catalog/search',json={'query':'背包'})
    assert response.status_code==503
    detail=response.json()['detail']
    assert detail['code']=='SHARED_RETRIEVAL_FAILED' and detail['failedStage']=='vector'
    assert detail['stageReceipts']==[receipt]
    assert 'private upstream text' not in response.text and 'secret' not in response.text
