"""图片检索的真实 SQLite/Qdrant 合同测试；编码替身不冒充模型效果验收。"""
import asyncio
import json
import time
from types import SimpleNamespace

from ag_ui.core import RunAgentInput
from agentscope.tool import FunctionTool
from fastapi import FastAPI, HTTPException
import httpx
import pytest

from app.application.tools.product_image_search_tool import build_product_image_search_tool
from app.application.usecases.catalog_search import CatalogSearchUseCase
from app.application.usecases.image_search import ImageSearchService
from app.domain.catalog.product_search_spec import ProductSearchSpec
from app.infrastructure.ag_ui_journal import AGUIJournal, JournalConflict
from app.infrastructure.context import ShoppingContext, ShoppingContextSnapshot
from app.infrastructure.embedding.multimodal_client import EMBEDDING_KEY, validate_vector
from app.infrastructure.eventbus import TradeEventBus
from app.infrastructure.identity import IdentityPolicy
from app.infrastructure.image_decoder import ImageDecoder, MAX_UPLOAD
from app.infrastructure.media_store import MediaStore, MediaError, attachment_ids
from app.infrastructure.persistence.context_evidence import ContextEvidenceStore
from app.infrastructure.persistence.in_memory_repositories import InMemoryProductRepository
from app.infrastructure.persistence.json_file_stores import JsonFileSessionStore
from app.infrastructure.vector.qdrant_image_index import QdrantImageIndex
from app.presentation.ag_ui import parse_intent
from app.presentation.media import register_media_routes
from tests.test_ag_ui_journal import body


class Encoder:
    key=EMBEDDING_KEY
    async def embed(self,data):
        return [1.0]+[0.0]*767


async def env(tmp_path, demo=False):
    store=MediaStore(tmp_path/"media.db")
    await store.initialize()
    repo=InMemoryProductRepository()
    service=ImageSearchService(store,ImageDecoder(tmp_path),Encoder(),QdrantImageIndex(tmp_path/"qdrant",EMBEDDING_KEY,demo=demo),CatalogSearchUseCase(repo),repo)
    return service


async def uploaded(store,buyer="b",session="s"):
    image=await store.add(buyer,session,b"\xff\xd8test",10,10)
    await store.bind([image["id"]],buyer,session,"r","m")
    await store.retain([image["id"]],buyer,session)
    return image["id"]


async def catalog(service, resource="photo1", pid="P1003",kind="product_photo"):
    p=await service.product_repo.find_by_id(pid)
    await service.store.catalog_put({"id":resource,"product_id":pid,"canonical_id":p.canonical_product_id or pid,"kind":kind,"source":"owned-catalog","license":"test-fixture","approved":True},b"\xff\xd8fixture",service.job_key)
    await service.index_once()


@pytest.mark.asyncio
async def test_private_lifecycle_owner_session_binding_expiry_and_delete(tmp_path):
    store=MediaStore(tmp_path/"media.db");await store.initialize()
    resource=await uploaded(store)
    assert await store.latest("b","s")== (resource,)
    for buyer,session in [("other","s"),("b","other")]:
        with pytest.raises(MediaError): await store.get(resource,buyer,session)
    await store.bind([resource],"b","s","r","m")
    with pytest.raises(MediaError): await store.bind([resource],"b","s","another-run","m")
    await store.delete(resource,"b")
    with pytest.raises(MediaError) as error: await store.get(resource,"b","s")
    assert error.value.status==410
    assert not await store.latest("b","s")
    draft=await store.add("b","s",b"secret",10,10)
    async with store.db() as db:
        await db.execute("UPDATE media_assets SET expires=? WHERE id=?",(time.time()-1,draft["id"]));await db.commit()
    await store.cleanup()
    async with store.db() as db:
        rows=await (await db.execute("SELECT length(data),deleted FROM media_assets")).fetchall()
        assert all(tuple(row)==(0,1) for row in rows)


@pytest.mark.parametrize("value",[["http://127.0.0.1"],["../../etc/passwd"],["img_"+"a"*32]*2,["img_"+str(i)*32 for i in range(4)],None,{},[1]])
def test_attachment_contract_rejects_untrusted_locations(value):
    with pytest.raises(MediaError): attachment_ids(value)


@pytest.mark.asyncio
async def test_photo_search_filters_dedupes_and_invalidates_removed_media(tmp_path):
    s=await env(tmp_path)
    try:
        resource=await uploaded(s.store)
        await catalog(s)
        await catalog(s,"photo2")
        await catalog(s,"illustration","P1018","illustration")
        assert await s.index.count()==2
        result=await s.execute("b","s",[resource],ProductSearchSpec("图片",ship_to="CN",top_k=8))
        assert len(result["hits"])==1
        assert result["hits"][0]["product_id"]=="P1003"
        assert result["hits"][0]["image_kind"]=="product_photo"
        for spec in [ProductSearchSpec("图",price_max_major=1),ProductSearchSpec("图",ship_to="ZZ"),ProductSearchSpec("图",category="数码配件")]:
            assert not (await s.execute("b","s",[resource],spec))["hits"]
        await s.store.catalog_remove("photo1");await s.store.catalog_remove("photo2")
        # 尚未清理 Qdrant 的短暂窗口也不能返回已撤回图片。
        assert not (await s.execute("b","s",[resource],ProductSearchSpec("图")))["hits"]
        await s.index_once();await s.index_once()
        assert await s.index.count()==0
    finally: await s.close()


@pytest.mark.asyncio
async def test_demo_is_separate_and_never_claims_sku_or_photo(tmp_path):
    s=await env(tmp_path,True)
    try:
        resource=await uploaded(s.store)
        await catalog(s,"demo1","P1003","illustration")
        result=await s.execute("b","s",[resource],ProductSearchSpec("图"))
        assert result["image_scope"]=="illustration_demo"
        assert result["hits"][0]["match_type"]=="category_illustration"
        assert "matched_sku_id" not in result["hits"][0]
        assert "示意" in result["notice"]
        await s.store.delete(resource,"b")
        with pytest.raises(MediaError): await s.execute("b","s",[resource],ProductSearchSpec("图"))
    finally: await s.close()


@pytest.mark.asyncio
async def test_outbox_is_idempotent_and_stale_image_does_not_match(tmp_path):
    s=await env(tmp_path)
    try:
        await catalog(s);await catalog(s)
        assert await s.index.count()==1
        async with s.store.db() as db:
            row=await (await db.execute("SELECT attempts,status FROM media_embedding_jobs")).fetchone()
            assert tuple(row)==(1,"ready")
            await db.execute("UPDATE product_image_media SET version=version+1");await db.commit()
        resource=await uploaded(s.store)
        assert not (await s.execute("b","s",[resource],ProductSearchSpec("图")))["hits"]
    finally: await s.close()


@pytest.mark.asyncio
async def test_empty_index_and_encoder_failure_are_explicit_not_keyword_fallback(tmp_path):
    s=await env(tmp_path)
    try:
        resource=await uploaded(s.store)
        assert (await s.execute("b","s",[resource],ProductSearchSpec("背包")))["reason"]=="image_index_empty"
        await catalog(s)
        async def fail(data): raise RuntimeError("unavailable")
        s.embedder.embed=fail
        with pytest.raises(MediaError,match="尚未执行图片匹配"):
            await s.execute("b","s",[resource],ProductSearchSpec("背包"))
    finally: await s.close()


@pytest.mark.asyncio
async def test_tool_schema_and_unauthorized_attachment(tmp_path):
    s=await env(tmp_path)
    tool=build_product_image_search_tool(s,TradeEventBus(),ContextEvidenceStore(tmp_path/"evidence.db"))
    assert FunctionTool(tool,is_read_only=True).name=="product_image_search_tool"
    token=ShoppingContext.set(ShoppingContextSnapshot("s","b","zh-CN","CNY",attachment_ids=()))
    try:
        result=await tool(attachment_ids=["img_"+"a"*32])
        assert "只能使用" in result.content[0].text
    finally:
        ShoppingContext.reset(token);await s.close()


@pytest.mark.asyncio
async def test_image_only_journal_preserves_refs_and_prevents_run_id_swap(tmp_path):
    request=body(query="");resource="img_"+"a"*32
    request["forwardedProps"]["attachments"]=[resource]
    model=RunAgentInput.model_validate(request)
    intent=parse_intent(model)
    assert intent.raw_query=="查找与所附图片相似的商品" and intent.attachment_ids==(resource,)
    journal=AGUIJournal(tmp_path/"journal.db");await journal.initialize()
    run,created=await journal.reserve(model.model_dump(by_alias=True),"b1","owner")
    projection={"messages":run["messages"],"state":{},"openMessages":[],"openTools":[]}
    journal._project(projection,{"type":"MESSAGES_SNAPSHOT","messages":[{"id":"u-r1","role":"user","content":"图片查询"}]},"r1")
    assert projection["messages"][0]["attachments"]==[{"id":resource}]
    model.forwarded_props["attachments"]=["img_"+"b"*32]
    with pytest.raises(JournalConflict): await journal.reserve(model.model_dump(by_alias=True),"b1","owner")


@pytest.mark.asyncio
async def test_http_auth_ownership_and_size_gate_precede_decoder(tmp_path):
    s=await env(tmp_path)
    app=FastAPI();app.state.identity_policy=IdentityPolicy(mode="hmac",secret="test-secret-for-image-authorization-123456789")
    app.state.session_store=JsonFileSessionStore(tmp_path/"sessions")
    register_media_routes(app,lambda:s)
    headers={"Authorization":"Bearer "+app.state.identity_policy.issue("b"),"Content-Type":"image/png"}
    resource=await uploaded(s.store)
    await app.state.session_store.assert_owner("s","b",create=True)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test") as c:
            assert (await c.get(f"/commerce/attachments/{resource}/thumbnail?buyer_id=b")).status_code==401
            assert (await c.get(f"/commerce/attachments/{resource}/thumbnail?buyer_id=other",headers=headers)).status_code==403
            assert (await c.get(f"/commerce/attachments/{resource}/thumbnail?buyer_id=b",headers=headers)).status_code==200
            assert (await c.post("/commerce/attachments?buyer_id=b&session_id=s",content=b"x"*(MAX_UPLOAD+1),headers=headers)).status_code==413
            assert (await c.post("/commerce/attachments?buyer_id=b&session_id=s",content=b"bad",headers={**headers,"Content-Type":"text/html"})).status_code==415
            assert (await c.delete(f"/commerce/attachments/{resource}?buyer_id=b",headers=headers)).status_code==200
            assert (await c.get(f"/commerce/attachments/{resource}/thumbnail?buyer_id=b",headers=headers)).status_code==410
    finally:
        await app.state.session_store.close();await s.close()


@pytest.mark.asyncio
async def test_decoder_fails_closed_without_sandbox(tmp_path):
    with pytest.raises(MediaError,match="未就绪"):
        await ImageDecoder(tmp_path).decode(b"anything")


@pytest.mark.asyncio
async def test_deleted_latest_reference_never_falls_back_to_an_older_image(tmp_path):
    store=MediaStore(tmp_path/"media.db");await store.initialize()
    old=await uploaded(store)
    new=await store.add("b","s",b"second image",10,10)
    await store.bind([new["id"]],"b","s","r2","m2")
    # 未实际发送的草稿不能替换当前引用。
    assert await store.latest("b","s")== (old,)
    await store.retain([new["id"]],"b","s")
    assert await store.latest("b","s")== (new["id"],)
    await store.delete(new["id"],"b")
    assert await store.latest("b","s")== ()


@pytest.mark.asyncio
async def test_sku_price_and_stock_are_verified_before_product_deduplication(tmp_path):
    from app.domain.catalog.money import Money
    from app.domain.catalog.sku import Sku
    s=await env(tmp_path)
    try:
        product=await s.product_repo.find_by_id("P1003")
        product.skus=[Sku("P1003-expensive","高价款",Money(50000,"CNY"),5),
                      Sku("P1003-budget","实图规格",Money(9900,"CNY"),3)]
        for resource,sku in [("expensive","P1003-expensive"),("budget","P1003-budget")]:
            await s.store.catalog_put({"id":resource,"product_id":"P1003","sku_id":sku,
                "canonical_id":product.canonical_product_id or "P1003","kind":"product_photo",
                "source":"owned","license":"fixture","approved":True},b"fixture",s.job_key)
            await s.index_once()
        resource=await uploaded(s.store)
        result=await s.execute("b","s",[resource],ProductSearchSpec("图",price_max_major=100))
        assert len(result["hits"])==1
        assert result["hits"][0]["matched_sku_id"]=="P1003-budget"
        product.skus[1].stock=0
        assert not (await s.execute("b","s",[resource],ProductSearchSpec("图",price_max_major=100)))["hits"]
    finally:
        await s.close()


@pytest.mark.asyncio
async def test_demo_upload_refuses_remote_identity_before_decoding(tmp_path):
    s=await env(tmp_path)
    app=FastAPI();app.state.identity_policy=IdentityPolicy(mode="demo")
    app.state.session_store=JsonFileSessionStore(tmp_path/"sessions")
    register_media_routes(app,lambda:s)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app,client=("192.0.2.1",1234)),base_url="http://test") as c:
            response=await c.post("/commerce/attachments?buyer_id=b&session_id=s",content=b"anything",headers={"Content-Type":"image/png"})
            assert response.status_code==403
    finally:
        await app.state.session_store.close();await s.close()


@pytest.mark.parametrize("vector",[[0]*768,[1]*767,[float("nan")]+[0]*767,[True]+[0]*767])
def test_reject_wrong_vector_identity_shape_and_norm(vector):
    with pytest.raises(ValueError): validate_vector(vector)
