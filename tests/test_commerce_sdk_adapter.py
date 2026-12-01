"""G只保留产品适配，传输委托中性的公共Commerce SDK。"""
import httpx
import pytest
from commerce.sdk import AsyncClient,CommerceError as SDKError
from app.domain.order.ports.trade_store import TradeStoreError
from app.infrastructure.central_commerce import CommerceClient


async def test_globex_transport_delegates_verified_identity_and_stable_request_to_public_sdk(monkeypatch):
    calls=[]
    async def buyer_rpc(self,op,**kwargs):calls.append((op,kwargs));return {'order_id':'same-order'}
    monkeypatch.setattr(AsyncClient,'buyer_rpc',buyer_rpc)
    client=CommerceClient('https://commerce.test','synthetic-gateway',transport=httpx.MockTransport(lambda request:pytest.fail('G绕开了公共SDK')))
    try:
        assert await client.rpc('get_order','buyer-1','session-1',{'request_id':'stable','order_id':'same-order'})=={'order_id':'same-order'}
        assert calls==[('get_order',{'buyer_id':'buyer-1','session_id':'session-1','params':{'request_id':'stable','order_id':'same-order'}})]
    finally:await client.close()


async def test_neutral_sdk_error_is_adapted_to_existing_product_error_contract(monkeypatch):
    async def buyer_rpc(self,*args,**kwargs):raise SDKError('VERSION_CONFLICT','版本已变化',409,{'expected':3})
    monkeypatch.setattr(AsyncClient,'buyer_rpc',buyer_rpc)
    client=CommerceClient('https://commerce.test','synthetic-gateway',transport=httpx.MockTransport(lambda request:pytest.fail('G绕开了公共SDK')))
    try:
        with pytest.raises(TradeStoreError) as caught:await client.rpc('prepare_order','buyer-1','session-1',{})
        assert caught.value.code=='VERSION_CONFLICT' and caught.value.http_status==409 and caught.value.details=={'expected':3}
    finally:await client.close()


async def test_globex_still_rejects_non_object_buyer_result_even_when_sdk_allows_merchant_json(monkeypatch):
    async def buyer_rpc(self,*args,**kwargs):return []
    monkeypatch.setattr(AsyncClient,'buyer_rpc',buyer_rpc)
    client=CommerceClient('https://commerce.test','synthetic-gateway',transport=httpx.MockTransport(lambda request:pytest.fail('G绕开了公共SDK')))
    try:
        with pytest.raises(TradeStoreError) as caught:await client.rpc('get_order','buyer-1')
        assert caught.value.code=='COMMERCE_INVALID_RESPONSE'
    finally:await client.close()


def test_globex_public_sdk_keeps_remote_http_disabled_by_default():
    with pytest.raises(ValueError):CommerceClient('http://remote.test','synthetic-gateway')
