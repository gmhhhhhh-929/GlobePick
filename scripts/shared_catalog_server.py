"""本工程独立启动商品向量所有者；生态模式显式指定已有目录并默认只复用。"""
import argparse
import hashlib
import json
from pathlib import Path
import uvicorn
from agent_core.retrieval import embedding_space_key
from agent_core.retrieval.local_models import EMBEDDING_MODEL, RERANKER_MODEL, model_version
from agent_core.retrieval.service import IndexedDocument, SharedVectorOwner, create_app
from app.infrastructure.persistence.catalog_ownership import load_catalog_ownership


def searchable_text(row):
    # 与 Globex product-text-v1 保持同一字段合同；hash 不一致时拒绝共用旧向量。
    highlights = ' '.join(f"{h['label']} {h.get('detail', '')}" for h in row.get('highlights', []))
    return ' '.join([row['title'], row.get('brand', ''), row.get('localized_category') or row.get('category', ''),
        row.get('origin_country', ''), row.get('description', ''), highlights,
        row.get('localized_material') or ' '.join(row.get('material_tags', [])),
        row.get('localized_category') or row.get('tax_category', '')])


def load_documents(catalog_path):
    raw=Path(catalog_path).read_bytes()
    source_hash=hashlib.sha256(raw).hexdigest()
    rows=[json.loads(line) for line in raw.decode('utf-8-sig').splitlines() if line.strip()]
    ownership=load_catalog_ownership(catalog_path,raw=raw,records=rows)
    documents=[]
    for row in rows:
        metadata=ownership.get(row['product_id'],{})
        documents.append(IndexedDocument(row['product_id'],searchable_text(row),{
            'id':row['product_id'],'name':row['title'],'category':row.get('category',''),
            'description':row.get('description',''),'sourcePlatform':row.get('source_platform',''),
            'sourceProvenance':'SYNTHETIC','sourceHash':source_hash,'sourceId':row['product_id'],
            'sourceNotice':f"{metadata['merchantName']}的教学商品目录；库存、成本和销量以经营记录为准。" if metadata else '教学商品资料；商家归属未登记，库存、成本和销量以经营记录为准。',**metadata}))
    return source_hash,documents


class CatalogVectorOwner(SharedVectorOwner):
    """仅补充产品归属投影；索引身份、向量内容与复用校验沿用通用底座。"""
    async def vector_query(self,vector,limit,product_ids=None):
        items=await super().vector_query(vector,limit,product_ids)
        for item in items:
            payload=self.by_id[item['productId']].payload
            item.update({key:payload[key] for key in ('merchantId','merchantName','catalogOwnershipHash') if key in payload})
        return items


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog', type=Path, default=Path('data/catalog-v3.jsonl'))
    parser.add_argument('--index-dir', type=Path, default=Path('data/shared-product-vectors/qdrant'))
    parser.add_argument('--collection', default='full_products_multilingual_minilm')
    parser.add_argument('--model-cache', type=Path, default=Path('.cache/multilingual-models'))
    parser.add_argument('--model-url', default='http://127.0.0.1:18081/v1')
    parser.add_argument('--port', type=int, default=18082)
    parser.add_argument('--build', action='store_true', help='仅独立课程首次建库；生态共享默认禁止创建/重建')
    args = parser.parse_args()
    source_hash, documents = load_documents(args.catalog)
    version = model_version(args.model_cache)
    owner = CatalogVectorOwner(index_dir=args.index_dir, collection=args.collection,
        documents=documents, source_fingerprint=source_hash,
        embedding_key=embedding_space_key('local://fastembed', EMBEDDING_MODEL, 384, version),
        dimension=384, embedding_model=EMBEDDING_MODEL, embedding_version=version,
        model_base_url=args.model_url, reranker_model=RERANKER_MODEL)
    uvicorn.run(create_app(owner, build=args.build), host='127.0.0.1', port=args.port)


if __name__ == '__main__': main()
