"""导入经审核的本地商品图片清单，事务写入媒体与待编码任务。无网络下载入口。"""
import argparse
import asyncio
import json
from pathlib import Path

from app.infrastructure.media_store import MediaStore
from app.infrastructure.image_decoder import ImageDecoder
from app.infrastructure.embedding.multimodal_client import EMBEDDING_KEY


async def run(args):
    store=MediaStore(args.data_dir/"media.db")
    await store.initialize()
    if args.retry_failed:
        async with store.db() as db:
            cursor=await db.execute("UPDATE media_embedding_jobs SET status='pending',attempts=0,lease_until=0 WHERE embedding_key=? AND status='failed'",
                                    (EMBEDDING_KEY+(":demo" if args.demo else ":photos"),))
            await db.commit()
        print(json.dumps({"retried":cursor.rowcount}))
        return
    if args.remove:
        await store.catalog_remove(args.remove)
        print("已撤回商品图片，搜索立即失效，索引由 worker 清理")
        return
    records=json.loads(args.manifest.read_text())
    catalog={p["product_id"]:p for p in map(json.loads,args.catalog.read_text().splitlines())}
    decoder=ImageDecoder(args.data_dir)
    imported=0
    for record in records:
        product=catalog.get(record["product_id"])
        if not product or (record.get("sku_id") and record["sku_id"] not in [s["sku_id"] for s in product["skus"]]):
            raise ValueError("商品或 SKU 绑定不在当前目录："+record["id"])
        if record["kind"]!="product_photo" and not args.demo:
            raise ValueError("正式索引拒绝示意图")
        if args.demo and record["kind"]!="illustration":
            raise ValueError("示意图库不能混入商品实图")
        path=(args.manifest.parent/record["file"]).resolve()
        if not path.is_relative_to(args.manifest.parent.resolve()) or path.stat().st_size>8*1024*1024:
            raise ValueError("图片路径必须位于清单目录内且不超过 8 MB")
        data,width,height=await decoder.decode(path.read_bytes())
        record["canonical_id"]=product.get("canonical_product_id") or product["product_id"]
        await store.catalog_put(record,data,EMBEDDING_KEY+(":demo" if args.demo else ":photos"))
        imported+=1
    print(json.dumps({"imported":imported,"scope":"illustration_demo" if args.demo else "product_photos"}))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--data-dir",type=Path,required=True)
    p.add_argument("--manifest",type=Path)
    p.add_argument("--catalog",type=Path,default=Path("data/catalog-v3.jsonl"))
    p.add_argument("--demo",action="store_true")
    p.add_argument("--remove")
    p.add_argument("--retry-failed",action="store_true")
    args=p.parse_args()
    if sum(bool(value) for value in (args.manifest,args.remove,args.retry_failed))!=1:
        p.error("选择一个操作：--manifest、--remove 或 --retry-failed")
    asyncio.run(run(args))
