"""真实验证 Globex 端口与共享商品索引：全量复用、向量召回、精排，不接受 BM25 降级。"""
import argparse
import asyncio
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import httpx

from app.application.usecases.catalog_search import CatalogSearchUseCase
from app.domain.catalog.product_search_spec import ProductSearchSpec
from app.infrastructure.context_usage import context_usage_sink
from app.infrastructure.embedding.openai_embedding_client import OpenAIEmbeddingClient
from app.infrastructure.persistence.in_memory_repositories import InMemoryProductRepository
from app.infrastructure.rerank.http_reranker import HttpReranker
from app.infrastructure.settings import load_settings
from app.infrastructure.vector.index_bootstrap import bootstrap_product_index
from app.infrastructure.vector.shared_product_index import SharedProductVectorIndex
from agent_core.retrieval.shared import SharedCatalogHTTPClient
from agent_core.retrieval.runtime import CORE_IMPORT_PATH, CORE_SOURCE_HASHES, CORE_SOURCE_FINGERPRINT

async def run(args):
    owner = SharedCatalogHTTPClient(args.shared_url)
    manifest = await owner.manifest()
    identity = manifest['modelIdentity']
    runtime = manifest.get('runtime') or {}
    assert runtime.get('coreSourceFingerprint') == CORE_SOURCE_FINGERPRINT, '共享服务运行中的底座源码指纹不一致'
    assert runtime.get('sourceHash') == CORE_SOURCE_HASHES['retrieval/service.py'], '共享服务运行中的实现不是当前源码'
    async with httpx.AsyncClient(timeout=15) as client:
        models = (await client.get(identity['endpoint'].removesuffix('/v1') + '/health')).json()
    model_runtime = models.get('runtime') or {}
    assert model_runtime.get('coreSourceFingerprint') == CORE_SOURCE_FINGERPRINT, '检索模型服务运行中的底座源码指纹不一致'
    assert model_runtime.get('sourceHash') == CORE_SOURCE_HASHES['retrieval/local_models.py'], '检索模型服务运行中的实现不是当前源码'

    settings = replace(load_settings(require_llm_key=False), embedding_base_url=identity['endpoint'],
        embedding_model=identity['model'], embedding_dim=identity['dimension'], embedding_version=identity['version'],
        embedding_api_key='', reranker_base_url=identity['endpoint']+'/rerank',
        reranker_model='Xenova/bge-reranker-base-int8', reranker_protocol='flat', reranker_api_key='local-model-service')
    repo = InMemoryProductRepository()
    index = SharedProductVectorIndex(settings, args.shared_url)
    embedder = OpenAIEmbeddingClient(settings)
    report, usage, cases = {}, [], []
    token = context_usage_sink.set(usage.append)
    try:
        complete = await bootstrap_product_index(repo, embedder, index, report=report)
        assert complete and report['embedded_products']==0 and report['reused_products']==3700, report
        for hybrid in (False, True):
            search = CatalogSearchUseCase(repo, embedder=embedder, vector_index=index,
                reranker=HttpReranker(settings, timeout_seconds=120), hybrid_enabled=hybrid,
                capture_retrieval_stages=hybrid)
            result = await search.execute(ProductSearchSpec(normalized_query='轻便旅行背包', top_k=5))
            expected = 'hybrid_rerank' if hybrid else 'embedding_rerank'
            assert result['recall_strategy']==expected and result['rerank_applied'] is True, result
            assert result['hits'], result
            cases.append({'strategy':result['recall_strategy'],'rerankApplied':True,
                'hitIds':[r['product_id'] for r in result['hits']],
                'stages':result.get('retrieval_stages')})
        shared = await owner.search('轻便旅行背包', limit=5)
        assert shared['mode']=='HYBRID_RERANK' and shared['actualModelCalls']==2
        assert shared['sharedIndex']==manifest['sharedIndex']
        assert shared['modelRequests'][0]['inputTokens']>0 and shared['modelRequests'][1]['inputTokens']>0
        async with httpx.AsyncClient(timeout=15) as client:
            mismatch = await client.post(args.shared_url+'/v1/catalog/vectors/query',json={
                'vector':[1.]*384,'embeddingKey':'wrong-model','limit':2})
            assert mismatch.status_code==409
            stale = await client.post(args.shared_url+'/v1/catalog/search',json={
                'query':'背包','expectedSourceFingerprint':'stale-catalog'})
            assert stale.status_code==409
        root = Path(__file__).resolve().parents[1]
        inputs = [root/'app/infrastructure/vector/shared_product_index.py',root/'app/infrastructure/embedding/openai_embedding_client.py',
                  root/'app/infrastructure/rerank/http_reranker.py',Path(__file__)]
        return {'passed':True,'schema':'agent-core.shared-rag-verification/1','manifest':manifest,
            'coreRuntime':{'actualImportPath':str(CORE_IMPORT_PATH),'sourceFingerprint':CORE_SOURCE_FINGERPRINT,'sourceHashes':CORE_SOURCE_HASHES},
            'modelServiceRuntime':model_runtime,'sharedServiceRuntime':runtime,
            'bootstrap':report,'cases':cases,'requestLedger':usage+shared['modelRequests'],
            'sharedSearch':{'mode':shared['mode'],'hitIds':[r['id'] for r in shared['items']],
                            'sharedIndex':shared['sharedIndex'],'modelIdentity':shared['modelIdentity']},
            'checks':{'sameIndex':True,'allProductVectorsReused':True,'newProductEmbeddings':0,
                      'denseAndHybridAndRerank':True,'wrongModelRejected':True,'staleCatalogRejected':True},
            'sourceHashes':{str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs}}
    finally:
        context_usage_sink.reset(token)
        await index.close()

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--shared-url',default='http://127.0.0.1:18082')
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=False)
    try:
        report = asyncio.run(run(args))
    except Exception as error:
        report = {'passed':False,'errorType':type(error).__name__}
        (args.output/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
        raise
    (args.output/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'passed':report['passed'],'bootstrap':report['bootstrap'],'checks':report['checks']},ensure_ascii=False))

if __name__=='__main__': main()
