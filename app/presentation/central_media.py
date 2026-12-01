"""买家受控素材代理；身份在宿主核验，商品可见性由中央服务判定。"""
import base64
import binascii
from hashlib import sha256
import re

from fastapi import HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response

from app.domain.order.ports.trade_store import TradeStoreError
from app.presentation.confirmations import confirmation_error
from app.presentation.identity import require_buyer


TYPES={'image/png','image/jpeg','image/webp'}
HEADERS={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'}


def decode_media(result,asset_id,item_id):
    if not isinstance(result,dict) or result.get('assetId')!=asset_id or result.get('itemId')!=item_id or result.get('contentType') not in TYPES:
        raise HTTPException(502,'中央商品图片回执无效')
    encoded=result.get('contentBase64')
    if not isinstance(encoded,str) or len(encoded)>4*((4*1024*1024+2)//3):raise HTTPException(502,'中央商品图片大小无效')
    try:content=base64.b64decode(encoded,validate=True)
    except (ValueError,binascii.Error):raise HTTPException(502,'中央商品图片编码无效') from None
    if not content or len(content)>4*1024*1024 or len(content)!=result.get('size') or sha256(content).hexdigest()!=result.get('sha256'):
        raise HTTPException(502,'中央商品图片完整性检查失败')
    if asset_id!='asset-'+result['sha256']:raise HTTPException(502,'中央商品图片身份不一致')
    return content


def register_central_media_routes(api,get_store):
    async def read(request,asset_id,item_id,buyer_id):
        buyer=await require_buyer(request,buyer_id)
        if not re.fullmatch(r'asset-[0-9a-f]{64}',asset_id):raise HTTPException(404,'商品图片不存在')
        store=get_store()
        if not getattr(store,'remote',False):raise HTTPException(503,'统一商品素材服务尚未就绪')
        try:result=await store.client.rpc('media.read',buyer,params={'assetId':asset_id,'itemId':item_id})
        except TradeStoreError as error:raise confirmation_error(error) from error
        return result,decode_media(result,asset_id,item_id)

    @api.get('/api/commerce-media/{asset_id}')
    async def image(request:Request,asset_id:str,item_id:str=Query(min_length=1,max_length=200),buyer_id:str=Query(min_length=1)):
        result,content=await read(request,asset_id,item_id,buyer_id)
        return Response(content,media_type=result['contentType'],headers=HEADERS)

    @api.get('/commerce/shared-media/{asset_id}')
    async def image_json(request:Request,asset_id:str,item_id:str=Query(min_length=1,max_length=200),buyer_id:str=Query(min_length=1)):
        # 前端现有认证请求可读取 JSON；不把身份令牌塞入 <img> URL。
        result,_=await read(request,asset_id,item_id,buyer_id)
        return JSONResponse({key:result[key] for key in ('assetId','itemId','contentType','contentBase64','sha256','size')},headers=HEADERS)
