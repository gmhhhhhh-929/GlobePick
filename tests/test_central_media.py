"""媒体BFF以买家认证访问中央，不接受URL或服务令牌透传。"""
import base64
from hashlib import sha256
from types import SimpleNamespace

from fastapi import FastAPI
from httpx import ASGITransport,AsyncClient
import pytest

from app.infrastructure.identity import IdentityPolicy
from app.infrastructure.central_commerce import CommerceError
from app.presentation.central_media import register_central_media_routes


@pytest.fixture
def app():
    content=b'validated central image bytes';digest=sha256(content).hexdigest()
    result={'assetId':'asset-'+digest,'itemId':'item-1','contentType':'image/png','size':len(content),'sha256':digest,'contentBase64':base64.b64encode(content).decode()}
    calls=[]
    class Client:
        async def rpc(self,op,buyer_id,session_id='',params=None):
            calls.append((op,buyer_id,params))
            if params['itemId']!='item-1':raise CommerceError('MEDIA_NOT_FOUND','没有可查看的图片',404)
            return result.copy()
    api=FastAPI();api.state.identity_policy=IdentityPolicy(mode='hmac',secret='x'*32)
    register_central_media_routes(api,lambda:SimpleNamespace(remote=True,client=Client()))
    return api,result,calls,content


async def test_binary_and_json_proxy_keep_identity_integrity_and_private_cache(app):
    api,result,calls,content=app
    headers={'Authorization':'Bearer '+api.state.identity_policy.issue('buyer-1')}
    async with AsyncClient(transport=ASGITransport(api),base_url='http://test') as client:
        query='?item_id=item-1&buyer_id=buyer-1'
        reply=await client.get('/api/commerce-media/'+result['assetId']+query,headers=headers)
        assert reply.status_code==200 and reply.content==content
        assert reply.headers['cache-control']=='private, no-store' and reply.headers['x-content-type-options']=='nosniff'
        value=await client.get('/commerce/shared-media/'+result['assetId']+query,headers=headers)
        assert value.status_code==200 and value.json()==result
    assert calls==[('media.read','buyer-1',{'assetId':result['assetId'],'itemId':'item-1'})]*2


async def test_missing_or_mismatched_buyer_never_calls_central_gateway(app):
    api,result,calls,_=app
    async with AsyncClient(transport=ASGITransport(api),base_url='http://test') as client:
        url='/api/commerce-media/'+result['assetId']+'?item_id=item-1&buyer_id=buyer-1'
        assert (await client.get(url)).status_code==401
        assert (await client.get(url,headers={'Authorization':'Bearer '+api.state.identity_policy.issue('other')})).status_code==403
    assert not calls


@pytest.mark.parametrize('field,value',[('contentBase64','not base64'),('sha256','0'*64),('size',1),('contentType','image/svg+xml'),('assetId','other'),('itemId','other')])
async def test_invalid_central_media_cannot_become_successful_image(app,field,value):
    api,result,_,_=app;asset_id=result['assetId'];result[field]=value
    async with AsyncClient(transport=ASGITransport(api),base_url='http://test') as client:
        reply=await client.get('/api/commerce-media/'+asset_id+'?item_id=item-1&buyer_id=buyer-1',headers={'Authorization':'Bearer '+api.state.identity_policy.issue('buyer-1')})
    assert reply.status_code==502


async def test_central_visibility_denial_is_not_replaced_by_local_media(app):
    api,result,_,_=app
    async with AsyncClient(transport=ASGITransport(api),base_url='http://test') as client:
        reply=await client.get('/api/commerce-media/'+result['assetId']+'?item_id=private-item&buyer_id=buyer-1',headers={'Authorization':'Bearer '+api.state.identity_policy.issue('buyer-1')})
    assert reply.status_code==404


async def test_real_central_asset_crosses_sdk_and_buyer_proxy_only_after_listing(tmp_path):
    """真实临时中央库 → 公共 SDK → G 代理；不是用模拟回执证明图片共享。"""
    from io import BytesIO
    from PIL import Image
    from commerce.api import Settings, create_app
    from commerce.persistence.database import CoreDatabase
    from commerce.sdk import AsyncClient as CentralClient
    from app.infrastructure.central_commerce import CommerceClient, RemoteTradeStore

    db=CoreDatabase(tmp_path/'shared-media.sqlite3')
    central=create_app(Settings(str(db.path),'test-buyer-token','test-merchant-token'),db=db)
    picture=BytesIO();Image.new('RGB',(9,7),'blue').save(picture,format='PNG');content=picture.getvalue()
    async with CentralClient('http://127.0.0.1','test-merchant-token',transport=ASGITransport(central)) as merchant:
        asset=await merchant.merchant_rpc('media.register',tenant_id='workspace-main',actor_id='owner',params={
            'contentBase64':base64.b64encode(content).decode(),'contentType':'image/png'})
    with db.transaction('workspace-main','owner') as repo:
        repo.save('shops',{'id':'shop','name':'测试店','platform':'Amazon','authorization':'已授权'})
        repo.save('products',{'id':'item','sku':'ITEM','name':'测试商品','itemStatus':'draft','onShelf':False,
            'sourceId':'P1','sourceSkuId':'S1','salePrice':10,'saleCurrency':'USD','salesShopIds':['shop'],
            'mediaRefs':[{'assetId':asset['assetId'],'role':'main'}]})
    client=CommerceClient('http://127.0.0.1','test-buyer-token',transport=ASGITransport(central))
    api=FastAPI();api.state.identity_policy=IdentityPolicy(mode='hmac',secret='x'*32)
    register_central_media_routes(api,lambda:RemoteTradeStore(client))
    try:
        async with AsyncClient(transport=ASGITransport(api),base_url='http://test') as browser:
            url='/api/commerce-media/'+asset['assetId']+'?item_id=item&buyer_id=buyer-1'
            headers={'Authorization':'Bearer '+api.state.identity_policy.issue('buyer-1')}
            assert (await browser.get(url,headers=headers)).status_code==404
            with db.transaction('workspace-main','owner') as repo:
                item=repo.get('products','item');repo.save('products',{**item,'itemStatus':'ready','onShelf':True})
            offer=(await client.rpc('offers','buyer-1',params={'items':[{'product_id':'P1','sku_id':'S1'}]}))['items'][0]
            assert offer['media_refs'][0]['asset_id']==asset['assetId']
            response=await browser.get(url,headers=headers)
            assert response.status_code==200 and response.content==content
            assert response.headers['cache-control']=='private, no-store'
    finally:await client.close()
