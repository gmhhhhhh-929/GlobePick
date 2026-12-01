import httpx
import pytest
from agent_core.retrieval.shared import SharedCatalogHTTPClient, SharedIndexError


@pytest.mark.asyncio
async def test_shared_search_requires_dense_and_rerank_provenance(monkeypatch):
    real = httpx.AsyncClient
    def factory(**kwargs):
        kwargs['transport'] = httpx.MockTransport(lambda req: httpx.Response(200, json={
            'items': [], 'mode': 'BM25', 'sourceFingerprint': 'catalog', 'sharedIndex': {'embeddingKey': 'same'}}))
        return real(**kwargs)
    monkeypatch.setattr(httpx, 'AsyncClient', factory)
    with pytest.raises(SharedIndexError):
        await SharedCatalogHTTPClient('http://localhost', source_fingerprint='catalog').search('背包')


@pytest.mark.asyncio
async def test_catalog_mismatch_is_not_silently_used(monkeypatch):
    real = httpx.AsyncClient
    def factory(**kwargs):
        kwargs['transport'] = httpx.MockTransport(lambda req: httpx.Response(200, json={
            'items': [], 'mode': 'HYBRID_RERANK', 'sourceFingerprint': 'other',
            'sharedIndex': {'embeddingKey': 'same'}, 'rerankProvenance': {'applied': True}}))
        return real(**kwargs)
    monkeypatch.setattr(httpx, 'AsyncClient', factory)
    with pytest.raises(SharedIndexError, match='目录指纹'):
        await SharedCatalogHTTPClient('http://localhost', source_fingerprint='catalog').search('背包')


@pytest.mark.asyncio
async def test_failed_pipeline_keeps_completed_and_failed_model_receipts(monkeypatch):
    receipts = [
        {'kind':'embedding','model':'embed','inputTokens':7,'outputTokens':None,'latencyMs':2.0,'usageSource':'provider','succeeded':True},
        {'kind':'rerank','model':'rank','inputTokens':None,'outputTokens':None,'latencyMs':3.0,'usageSource':'unknown','succeeded':False,'errorType':'HTTPStatusError','errorCode':'HTTP_503'},
    ]
    real = httpx.AsyncClient
    def factory(**kwargs):
        kwargs['transport'] = httpx.MockTransport(lambda req: httpx.Response(503,json={'detail':{
            'code':'SHARED_RETRIEVAL_FAILED','message':'未完成完整检索','failedStage':'rerank','stageReceipts':receipts}}))
        return real(**kwargs)
    monkeypatch.setattr(httpx,'AsyncClient',factory)
    with pytest.raises(SharedIndexError) as failure:
        await SharedCatalogHTTPClient('http://localhost').search('背包')
    assert failure.value.failed_stage == 'rerank'
    assert failure.value.stage_receipts == receipts
    assert failure.value.stage_receipts[0]['inputTokens'] == 7


@pytest.mark.asyncio
async def test_transport_failure_does_not_invent_provider_model_call(monkeypatch):
    real = httpx.AsyncClient
    def factory(**kwargs):
        def fail(req): raise httpx.ConnectError('private transport detail',request=req)
        kwargs['transport'] = httpx.MockTransport(fail)
        return real(**kwargs)
    monkeypatch.setattr(httpx,'AsyncClient',factory)
    with pytest.raises(SharedIndexError) as failure:
        await SharedCatalogHTTPClient('http://localhost').search('背包')
    assert failure.value.stage_receipts == []
    assert 'private transport detail' not in str(failure.value)
