from app.infrastructure.persistence.catalog_ownership import load_catalog_ownership
"""目录归属只影响元数据；隔离向量库使用已知测试向量，不调用模型或作者索引。"""
import hashlib
import json
from pathlib import Path
import httpx
import pytest
from agent_core.retrieval.service import create_app
from scripts.shared_catalog_server import CatalogVectorOwner, load_documents

CATALOG_HASH='1d192e624567af3a034512ae40b805ae5fc2909102c0e4abb7f94956a4b1dbeb'
TEXT_HASHES_HASH='f05ac54c20b330ecace0cd19844edd8ed8f63f73ce186b9b3a83c377aa4d4fad'


def verify_full_catalog(root):
    path=root/'data/catalog-v3.jsonl'
    fingerprint,docs=load_documents(path)
    assert len(docs)==3700 and fingerprint==CATALOG_HASH
    assert hashlib.sha256(path.read_bytes()).hexdigest()==CATALOG_HASH
    assert all(d.payload['merchantId']=='merchant-main' and d.payload['merchantName']=='泡' for d in docs)
    assert all(d.payload['sourceHash']==CATALOG_HASH and d.payload['catalogOwnershipHash'] for d in docs)
    hashes={d.id:hashlib.sha256(d.text.encode()).hexdigest() for d in docs}
    assert hashlib.sha256(json.dumps(hashes,sort_keys=True,separators=(',',':')).encode()).hexdigest()==TEXT_HASHES_HASH
    return docs


def example_manifest(path):
    raw=json.dumps({'product_id':'one','title':'测试目录商品','skus':[]}).encode()
    path.write_bytes(raw)
    return {'schema':'commerce.catalog-ownership/1','catalogSha256':hashlib.sha256(raw).hexdigest(),'owners':[{'merchantId':'merchant-main','merchantName':'泡','productIds':['one']}]}


@pytest.mark.parametrize('change',['fingerprint','missing','duplicate','foreign'])
def test_invalid_ownership_is_rejected_before_adopting_merchant(tmp_path,change):
    path=tmp_path/'catalog.jsonl';manifest=example_manifest(path)
    if change=='fingerprint':manifest['catalogSha256']='wrong'
    elif change=='missing':manifest['owners'][0]['productIds']=[]
    elif change=='duplicate':manifest['owners'][0]['productIds'].append('one')
    else:manifest['owners'][0]['productIds']=['foreign']
    path.with_name('catalog-ownership-v1.json').write_text(json.dumps(manifest))
    with pytest.raises(ValueError):load_catalog_ownership(path)


def test_custom_catalog_without_sidecar_has_no_assumed_merchant(tmp_path):
    path=tmp_path/'catalog.jsonl';example_manifest(path)
    assert load_catalog_ownership(path)=={}


@pytest.mark.asyncio
async def test_metadata_only_vector_owner_reuses_existing_vectors_and_returns_ownership_over_http(tmp_path):
    from qdrant_client.models import Distance,VectorParams,PointStruct
    docs=verify_full_catalog(ROOT)[:2]
    owner=CatalogVectorOwner(index_dir=tmp_path/'vectors',collection='products',documents=docs,
        source_fingerprint=CATALOG_HASH,embedding_key='isolated-test-space',dimension=2,
        embedding_model='no-provider',embedding_version='v1',model_base_url='http://127.0.0.1:1',reranker_model='no-provider')
    async def provider_must_not_run(*args,**kwargs):raise AssertionError('仅增加归属元数据不得重嵌入')
    owner.model_request=provider_must_not_run
    try:
        await owner.client.create_collection('products',vectors_config=VectorParams(size=2,distance=Distance.COSINE))
        expected=[PointStruct(id=owner.point_id(d.id),vector=[1.,0.],payload=owner.expected_payload(d)) for d in docs]
        await owner.client.upsert('products',points=expected,wait=True)
        await owner.initialize(build=False)
        assert owner.manifest()['sharedIndex']['reusedCount']==2
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(owner)),base_url='http://test') as client:
            response=await client.post('/v1/catalog/vectors/query',json={'vector':[1.,0.],'limit':2,'embeddingKey':owner.embedding_key,'expectedSourceFingerprint':CATALOG_HASH})
        assert response.status_code==200
        rows=response.json()['items']
        assert len(rows)==2 and all(row['merchantId']=='merchant-main' and row['merchantName']=='泡' for row in rows)
        stored=await owner.client.retrieve('products',ids=[p.id for p in expected],with_vectors=True,with_payload=True)
        before={str(p.id):(p.vector,p.payload) for p in expected}
        assert {str(p.id):(p.vector,p.payload) for p in stored}==before
        assert all('merchantId' not in p.payload for p in stored), '归属不写入或改写向量点'
    finally:await owner.close()


def test_globex_all_products_receive_ownership_without_changing_search_text():
    from app.infrastructure.persistence.seed_products import build_seed_products
    docs=verify_full_catalog(ROOT)
    products=build_seed_products()
    assert len(products)==3700
    assert all(p.merchant_id=='merchant-main' and p.merchant_name=='泡' for p in products)
    assert {p.product_id:p.searchable_text() for p in products}=={d.id:d.text for d in docs}

ROOT=Path(__file__).resolve().parents[1]

