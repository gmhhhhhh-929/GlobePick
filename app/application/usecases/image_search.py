"""图片召回 → 目录资格过滤 → 商品去重。示意集合与实图集合严格分开。"""
import asyncio
from collections import Counter
import logging
import time

from app.infrastructure.media_store import MediaError, attachment_ids
from app.domain.catalog.ports.multimodal_ports import ImageEmbedder, ImageVectorIndex

logger=logging.getLogger(__name__)


class ImageSearchService:
    def __init__(self, store, decoder, embedder: ImageEmbedder, index: ImageVectorIndex, catalog_search, product_repo, *, threshold=.75):
        self.store,self.decoder,self.embedder,self.index=store,decoder,embedder,index
        self.catalog_search,self.product_repo,self.threshold=catalog_search,product_repo,threshold
        self.job_key=embedder.key+(":demo" if index.demo else ":photos")
        self.worker_task=None
        self.last_index_error=None

    async def start(self):
        await self.store.initialize()
        if not await self.index.count():
            async with self.store.db() as db:
                await db.execute("UPDATE media_embedding_jobs SET status='pending',attempts=0,lease_until=0 WHERE embedding_key=?",(self.job_key,))
                await db.commit()
        self.worker_task=asyncio.create_task(self._worker(),name="image-index-worker")

    async def close(self):
        if self.worker_task:
            self.worker_task.cancel()
            await asyncio.gather(self.worker_task,return_exceptions=True)
        await self.index.close()

    async def _worker(self):
        while True:
            try:
                await self.store.cleanup()
                if not await self.index_once():
                    await asyncio.sleep(3)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_index_error=type(exc).__name__
                logger.warning("图片索引任务失败：%s",type(exc).__name__)
                await asyncio.sleep(5)

    async def index_once(self):
        job=await self.store.claim(self.job_key)
        if not job:
            return False
        try:
            record=await self.store.catalog(job["media_id"])
            if not record or record["kind"]!=("illustration" if self.index.demo else "product_photo"):
                await self.index.remove(job["media_id"])
            else:
                vector=await self.embedder.embed(record["data"])
                # 写入途中媒体被替换时不要宣告旧内容已就绪；新任务继续重建。
                fresh=await self.store.catalog(record["id"])
                if fresh and fresh["version"]==job["version"]:
                    await self.index.upsert(record,vector)
                else:
                    await self.index.remove(record["id"])
            await self.store.finish(job)
            self.last_index_error=None
        except Exception as exc:
            self.last_index_error=type(exc).__name__
            await self.store.finish(job,type(exc).__name__)
        return True

    async def execute(self, buyer, session, ids, spec):
        started=time.monotonic()
        attachment_ids(list(ids))
        if not ids:
            raise MediaError("请先在本次会话上传商品参考图")
        records=[await self.store.get(i,buyer,session) for i in ids]
        if any(not r["run_id"] for r in records):
            raise MediaError("图片尚未发送到会话",409)
        base={"hits":[],"total_candidates":0,"rerank_applied":False,"recall_strategy":"image_embedding",
              "match_type":"category_illustration" if self.index.demo else "visual_similar",
              "image_scope":"illustration_demo" if self.index.demo else "product_photos",
              "notice":"当前为示意图库，只比较视觉与品类，不证明商品实物外观或同款。" if self.index.demo else "视觉相似不等于同款，规格与库存以商品目录为准。"}
        if not await self.index.count():
            return {**base,"reason":"image_index_empty","notice":"商品图片索引尚未就绪，暂时无法以图查找。"}
        products=await self.product_repo.list_all()
        eligible={}
        rejected=Counter()
        for product in products:
            reasons=[self.catalog_search.image_reject_reason(product,spec,sku) for sku in product.skus]
            reason=None if None in reasons else (reasons[0] if reasons else "out_of_stock")
            if reason:
                rejected[reason]+=1
            else:
                eligible[product.product_id]=product
        found={}
        for record in records:
            try:
                vector=await self.embedder.embed(record["data"])
            except asyncio.CancelledError:
                raise
            except Exception:
                raise MediaError("图片编码服务暂不可用，请稍后重试；尚未执行图片匹配",503) from None
            # 删除与检索并发时，编码结束后再次验证，拒绝交付已删除图片的结果。
            await self.store.get(record["id"],buyer,session)
            for score,payload in await self.index.search(vector,list(eligible),limit=256):
                if score<self.threshold:
                    continue
                media=await self.store.catalog(payload["id"])
                if not media or media["version"]!=payload["version"] or media["sha256"]!=payload["sha256"]:
                    continue
                product=eligible.get(media["product_id"])
                if product is None:
                    continue
                # 先保留各图片命中，交易资格复核后再按商品去重，避免高分缺货规格遮住可售规格。
                key=media["id"]
                if key not in found or score>found[key][0]:
                    found[key]=(score,product,media)
        # 价格/库存以当前仓库为准；向量 payload 永远不是交易事实。
        seen=set()
        for score,product,media in sorted(found.values(),key=lambda x:x[0],reverse=True):
            refreshed=await self.product_repo.find_by_ids([product.product_id])
            product=refreshed[0] if refreshed else None
            if not product:
                continue
            canonical=product.canonical_product_id or product.product_id
            if canonical in seen:
                continue
            primary=product.find_sku(media["sku_id"]) if media["sku_id"] and not self.index.demo else next(
                (sku for sku in product.skus if not self.catalog_search.image_reject_reason(product,spec,sku)),None)
            if not primary or self.catalog_search.image_reject_reason(product,spec,primary):
                continue
            card=self.catalog_search.image_card(score,product,spec,primary)
            card.update(matched_media_id=media["id"],match_type=base["match_type"],
                image_url="/commerce/catalog-images/"+media["id"],image_kind=media["kind"],
                image_alt=product.title+("：品类示意，非实物照片" if self.index.demo else "：商品目录图片"))
            # 只有实际绑定 SKU 的实图才提供这一证据，不把 SPU 视觉命中猜成规格命中。
            if media["sku_id"] and not self.index.demo:
                card["matched_sku_id"]=media["sku_id"]
            base["hits"].append(card)
            seen.add(canonical)
            if len(base["hits"])>=min(spec.top_k,12):
                break
        for resource in ids:
            await self.store.get(resource,buyer,session)
        base.update(total_candidates=len({p.canonical_product_id or p.product_id for _,p,_ in found.values()}),filtered_out=dict(rejected),elapsed_ms=round((time.monotonic()-started)*1000),
            reason=None if base["hits"] else "no_eligible_visual_match")
        return base
