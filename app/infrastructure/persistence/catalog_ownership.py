"""目录归属旁车清单：绑定完整商品文件，仅提供商家元数据，不改变库存或检索文本。"""
from __future__ import annotations
import hashlib
import json
from pathlib import Path

OWNERSHIP_FILENAME = 'catalog-ownership-v1.json'


def ownership_path(catalog_path):
    adjacent=Path(catalog_path).with_name(OWNERSHIP_FILENAME)
    if adjacent.is_file() or Path(catalog_path).name!='catalog-v3.jsonl':return adjacent
    return Path(__file__).resolve().parents[3]/'configs'/OWNERSHIP_FILENAME


def load_catalog_ownership(catalog_path, *, raw=None, records=None):
    path=ownership_path(catalog_path)
    if not path.is_file():
        return {}
    raw=Path(catalog_path).read_bytes() if raw is None else raw
    rows=records if records is not None else [json.loads(line) for line in raw.decode('utf-8-sig').splitlines() if line.strip()]
    ids=[row['product_id'] for row in rows]
    metadata_raw=path.read_bytes()
    manifest=json.loads(metadata_raw.decode('utf-8-sig'))
    if not isinstance(manifest,dict):raise ValueError('商品归属清单必须为对象')
    if manifest.get('schema')!='commerce.catalog-ownership/1' or manifest.get('catalogSha256')!=hashlib.sha256(raw).hexdigest():
        raise ValueError('商品归属清单与来源目录指纹不匹配，不能认定商家归属')
    if len(ids)!=len(set(ids)):
        raise ValueError('来源目录存在重复商品编号，不能关联归属')
    owners=manifest.get('owners')
    if not isinstance(owners,list) or not owners:
        raise ValueError('商品归属清单缺少商家与商品范围')
    fingerprint=hashlib.sha256(metadata_raw).hexdigest()
    result={};known_ids=set(ids)
    for owner in owners:
        if not isinstance(owner,dict):
            raise ValueError('商品归属记录必须为对象')
        merchant_id,merchant_name=owner.get('merchantId'),owner.get('merchantName')
        if not all(isinstance(value,str) and value.strip() and len(value)<=200 for value in (merchant_id,merchant_name)):
            raise ValueError('商品归属需要明确商家编号和名称')
        product_ids=owner.get('productIds')
        if not isinstance(product_ids,list) or not product_ids:
            raise ValueError('商品归属需要明确商品编号列表')
        for product_id in product_ids:
            if not isinstance(product_id,str) or product_id not in known_ids or product_id in result:
                raise ValueError('商品归属含重复、未知或无效商品编号')
            result[product_id]={'merchantId':merchant_id,'merchantName':merchant_name,'catalogOwnershipHash':fingerprint}
    if set(result)!=set(ids):
        raise ValueError('商品归属清单未覆盖完整来源目录')
    return result
