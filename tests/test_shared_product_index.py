import hashlib
from types import SimpleNamespace
import pytest
from app.infrastructure.vector.shared_product_index import SharedProductVectorIndex

@pytest.mark.asyncio
async def test_remote_index_checks_model_and_text_before_reuse():
    settings = SimpleNamespace(embedding_model='m', embedding_dim=2, embedding_version='v', embedding_base_url='http://model/v1')
    index = SharedProductVectorIndex(settings, 'http://owner')
    class Client:
        async def manifest(self):
            return {'sourceFingerprint':'catalog','modelIdentity': {'model':'m','dimension':2,'version':'v','endpoint':'http://model/v1'}, 'sharedIndex':{'embeddingKey':'old-key'}}
        async def request(self,path,body): return {'verified':len(body['documents'])}
    index.client = Client()
    product = SimpleNamespace(product_id='p',searchable_text=lambda:'背包')
    assert await index.products_needing_embeddings([product]) == []
    assert index.embedding_key == 'old-key'

@pytest.mark.asyncio
async def test_mismatched_query_model_does_not_query_old_space():
    settings = SimpleNamespace(embedding_model='wrong',embedding_dim=2,embedding_version='v',embedding_base_url='http://model/v1')
    index = SharedProductVectorIndex(settings,'http://owner')
    class Client:
        async def manifest(self): return {'modelIdentity':{'model':'m','dimension':2,'version':'v','endpoint':'http://model/v1'},'sharedIndex':{'embeddingKey':'old-key'}}
    index.client = Client()
    with pytest.raises(ValueError,match='查询模型'):
        await index.search([1.,2.],5)

@pytest.mark.asyncio
async def test_same_embedding_key_cannot_switch_catalog_after_first_manifest(monkeypatch):
    import json
    import httpx
    from agent_core.retrieval.shared import SharedIndexError
    settings=SimpleNamespace(embedding_model='m',embedding_dim=2,embedding_version='v',embedding_base_url='http://model/v1')
    index=SharedProductVectorIndex(settings,'http://owner')
    switched=[False]
    requests=[]
    def handler(request):
        if str(request.url).endswith('manifest'):
            return httpx.Response(200,json={'sourceFingerprint':'old','modelIdentity':{'model':'m','dimension':2,'version':'v','endpoint':'http://model/v1'},'sharedIndex':{'embeddingKey':'same'}})
        requests.append(json.loads(request.content))
        return httpx.Response(200,json={'sourceFingerprint':'new' if switched[0] else 'old',
            'sharedIndex':{'embeddingKey':'same'},'items':[{'productId':'p','score':.5}]})
    real=httpx.AsyncClient
    def factory(**kwargs):
        kwargs['transport']=httpx.MockTransport(handler)
        return real(**kwargs)
    monkeypatch.setattr(httpx,'AsyncClient',factory)
    assert (await index.search([1.,.1],5))[0].product_id=='p'
    switched[0]=True
    with pytest.raises(SharedIndexError,match='目录指纹'):
        await index.search([1.,.1],5)
    assert requests[-1]['expectedSourceFingerprint']=='old'

@pytest.mark.asyncio
async def test_parallel_first_queries_bind_one_immutable_manifest():
    import asyncio
    settings=SimpleNamespace(embedding_model='m',embedding_dim=2,embedding_version='v',embedding_base_url='http://model/v1')
    index=SharedProductVectorIndex(settings,'http://owner')
    class Client:
        calls=0
        async def manifest(self):
            self.calls+=1
            await asyncio.sleep(0)
            return {'sourceFingerprint':'catalog-'+str(self.calls),'modelIdentity':{'model':'m','dimension':2,'version':'v','endpoint':'http://model/v1'},'sharedIndex':{'embeddingKey':'same'}}
    index.client=Client()
    a,b=await asyncio.gather(index._ready(),index._ready())
    assert index.client.calls==1
    assert a['sourceFingerprint']==b['sourceFingerprint']==index.client.source_fingerprint
