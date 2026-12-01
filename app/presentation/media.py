"""聊天图片为私有资源；商品目录图片独立公开，禁止 URL 导入。"""
import asyncio

from fastapi import HTTPException, Query, Request
from fastapi.responses import Response

from app.infrastructure.media_store import MediaError
from app.infrastructure.image_decoder import MAX_UPLOAD
from app.presentation.identity import require_buyer, require_session, identity_policy
from urllib.parse import urlsplit


def require_image_identity(request):
    if identity_policy(request).mode == "hmac":
        return
    local={"127.0.0.1","localhost","::1"}
    if (not request.client or request.client.host not in local or request.url.hostname not in local
            or (request.headers.get("origin") and urlsplit(request.headers["origin"]).hostname not in local)):
        raise HTTPException(403,"图片上传需要签名身份；演示仅限本机访问")


def register_media_routes(api,get_service):
    def service():
        value=get_service()
        if value is None:
            raise HTTPException(503,"图片搜索尚未启用")
        return value

    @api.get("/commerce/image-search/status")
    async def status(request: Request,buyer_id: str=Query(min_length=1)):
        await require_buyer(request,buyer_id)
        value=get_service()
        if value is None:
            return {"enabled":False}
        return {"enabled":True,"indexed_images":await value.index.count(),
                "scope":"illustration_demo" if value.index.demo else "product_photos",
                "index_error":value.last_index_error}

    @api.post("/commerce/attachments")
    async def upload(request: Request,buyer_id: str=Query(min_length=1),session_id: str=Query(min_length=1,max_length=200)):
        buyer=await require_buyer(request,buyer_id)
        require_image_identity(request)
        await require_session(request,buyer,session_id,create=True)
        value=service()
        if request.headers.get("content-type","").split(";")[0] not in {"image/jpeg","image/png","image/webp"}:
            raise HTTPException(415,"请选择 JPG、PNG 或 WebP 静态图片")
        raw=bytearray()
        try:
            async with asyncio.timeout(30):
                async for chunk in request.stream():
                    if len(raw)+len(chunk)>MAX_UPLOAD:
                        raise MediaError("图片不能超过 8 MB",413)
                    raw.extend(chunk)
            data,width,height=await value.decoder.decode(bytes(raw))
            return await value.store.add(buyer,session_id,data,width,height)
        except TimeoutError:
            raise HTTPException(408,"图片上传超时，请重试") from None
        except MediaError as exc:
            raise HTTPException(exc.status,str(exc)) from None

    @api.get("/commerce/attachments/{resource}/thumbnail")
    async def thumbnail(resource: str,request: Request,buyer_id: str=Query(min_length=1)):
        buyer=await require_buyer(request,buyer_id)
        require_image_identity(request)
        try:
            row=await service().store.get(resource,buyer)
            await require_session(request,buyer,row["session"])
            return Response(row["data"],media_type="image/jpeg",headers={"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff"})
        except MediaError as exc:
            raise HTTPException(exc.status,str(exc)) from None

    @api.delete("/commerce/attachments/{resource}")
    async def remove(resource: str,request: Request,buyer_id: str=Query(min_length=1)):
        buyer=await require_buyer(request,buyer_id)
        require_image_identity(request)
        try:
            await service().store.delete(resource,buyer)
            return {"deleted":True}
        except MediaError as exc:
            raise HTTPException(exc.status,str(exc)) from None

    @api.get("/commerce/catalog-images/{resource}")
    async def catalog_image(resource: str):
        row=await service().store.catalog(resource)
        if not row:
            raise HTTPException(404,"目录图片不存在")
        return Response(row["data"],media_type="image/jpeg",headers={"Cache-Control":"no-cache","X-Content-Type-Options":"nosniff"})
