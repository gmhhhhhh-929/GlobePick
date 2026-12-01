"""原生结账只传买家选择的销售店铺标识，不接受客户端平台事实。"""
import json
import httpx
import pytest
from fastapi import FastAPI
from app.infrastructure.central_commerce import CommerceClient,RemoteConfirmationService
from app.infrastructure.identity import IdentityPolicy
from app.infrastructure.persistence.json_file_stores import JsonFileSessionStore
from app.presentation.confirmations import register_confirmation_routes

CHANNELS=[{"shop_id":"shop-amazon","platform":"Amazon","shop_name":"合成Amazon店","site":"US"},{"shop_id":"shop-shopee","platform":"Shopee","shop_name":"合成Shopee店","site":"SG"}]
POLICY=IdentityPolicy(mode="hmac",secret="synthetic-sales-channel-secret-at-least-32-bytes")

@pytest.fixture
async def channel_bff(tmp_path):
    calls=[]
    def handler(request):
        body=json.loads(request.content);calls.append(body)
        if body['params'].get('shop_id')=='issue-list':return httpx.Response(422,json={'error':{'code':'INVALID_CHANNEL','message':'店铺资料无效','details':[{'code':'SHOP_RETIRED','shopId':'shop-old'}]}})
        if body['params'].get('shop_id')=='need-choice':return httpx.Response(409,json={'error':{'code':'SALES_CHANNEL_REQUIRED','message':'请在下单表单选择销售店铺','details':{'sales_channels':CHANNELS}}})
        return httpx.Response(200,json={'result':{'confirmation_required':True,'confirmation':{'payload':{'sales_channel':{**CHANNELS[1],'revision':3}}}}})
    client=CommerceClient('https://central.test','synthetic-gateway',transport=httpx.MockTransport(handler));service=RemoteConfirmationService(client)
    app=FastAPI();sessions=JsonFileSessionStore(tmp_path);app.state.session_store=sessions;app.state.identity_policy=POLICY
    register_confirmation_routes(app,lambda:service)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://globex.test',headers={'Authorization':'Bearer '+POLICY.issue('buyer-1')}) as browser:yield browser,calls
    await client.close();await sessions.close()


def body(**extra):return {'buyer_id':'buyer-1','session_id':'session-1','request_id':'channel-once','items':[{'product_id':'P1','sku_id':'S1','quantity':1}],'shipping_address':{'recipient_name':'合成买家','country':'CN','state':'上海','city':'上海','address_line':'合成测试地址','postal_code':'200000','phone':''},**extra}

async def test_explicit_shop_reaches_central_while_platform_is_frozen_by_server(channel_bff):
    browser,calls=channel_bff
    response=await browser.post('/commerce/confirmations/orders',json=body(shop_id='shop-shopee'))
    assert response.status_code==200,response.text
    assert calls[-1]['params']['shop_id']=='shop-shopee'
    assert response.json()['confirmation']['payload']['sales_channel']['platform']=='Shopee'
    assert 'platform' not in calls[-1]['params']

async def test_unique_channel_can_be_omitted_and_central_missing_choice_details_are_preserved(channel_bff):
    browser,calls=channel_bff
    response=await browser.post('/commerce/confirmations/orders',json=body())
    assert response.status_code==200 and 'shop_id' not in calls[-1]['params']
    refused=await browser.post('/commerce/confirmations/orders',json=body(shop_id='need-choice'))
    assert refused.status_code==409,refused.text
    assert refused.json()['detail']['code']=='SALES_CHANNEL_REQUIRED'
    assert refused.json()['detail']['details']['sales_channels']==CHANNELS

@pytest.mark.parametrize('extra',[{'platform':'Amazon'},{'sales_channel':CHANNELS[0]},{'shop_id':''}])
async def test_browser_cannot_supply_frozen_platform_or_invalid_shop(channel_bff,extra):
    browser,calls=channel_bff
    response=await browser.post('/commerce/confirmations/orders',json=body(**extra))
    assert response.status_code==422
    assert not calls

async def test_structured_issue_lists_survive_public_sdk_and_globex_error_adapter(channel_bff):
    browser,_=channel_bff
    response=await browser.post('/commerce/confirmations/orders',json=body(shop_id='issue-list'))
    assert response.status_code==422,response.text
    assert response.json()['detail']['details']==[{'code':'SHOP_RETIRED','shopId':'shop-old'}]
