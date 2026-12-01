"""买家人工售后 BFF：身份、版本和白名单输入，中央核定额度与动作。"""
import importlib
import json

import httpx
import pytest
from fastapi import FastAPI

from app.infrastructure.central_commerce import CommerceClient, RemoteTradeStore
from app.infrastructure.identity import IdentityPolicy
from app.infrastructure.persistence.json_file_stores import JsonFileSessionStore

POLICY = IdentityPolicy(mode="hmac", secret="synthetic-aftersale-session-secret-at-least-32-bytes")


@pytest.fixture
async def aftersale_bff(tmp_path):
    calls=[]
    def handler(request):
        body=json.loads(request.content); calls.append(body)
        assert request.headers["authorization"]=="Bearer synthetic-gateway"
        result={"case":{"case_id":"case-1","order_id":"order-1","revision":1,"status":"REQUESTED","is_mock":True}}
        if body["op"]=="get_aftersale_eligibility":result={"order_id":"order-1","order_revision":4,"currency":"CNY","refundable_amount_minor":4200,"can_apply":True,"lines":[]}
        if body["op"]=="list_aftersales":result={"cases":[result["case"]],"total":1,"offset":0,"limit":20}
        return httpx.Response(200,json={"result":result})
    central=CommerceClient("https://central.test","synthetic-gateway",transport=httpx.MockTransport(handler))
    store=RemoteTradeStore(central);sessions=JsonFileSessionStore(tmp_path)
    app=FastAPI();app.state.identity_policy=POLICY;app.state.session_store=sessions
    # 首轮未注册入口得到404；实现后通过同一真实ASGI入口验证。
    try:module=importlib.import_module("app.presentation.central_aftersales")
    except ModuleNotFoundError:module=None
    if module:module.register_aftersale_routes(app,lambda:store)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://globex.test",headers={"Authorization":"Bearer "+POLICY.issue("buyer-1")}) as browser:
        yield browser,calls,sessions
    await central.close();await sessions.close()


def application(**extra):
    return {"request_id":"apply-once","session_id":"session-1","expected_order_revision":4,
        "kind":"CANCEL_REFUND","lines":[{"line_id":"line-1","quantity":1,"amount_minor":4200}],"reason":"改变购买计划",**extra}


async def test_aftersale_routes_forward_only_verified_buyer_and_typed_command(aftersale_bff):
    browser,calls,_=aftersale_bff
    eligible=await browser.get("/commerce/orders/order-1/aftersales/eligibility?buyer_id=buyer-1")
    assert eligible.status_code==200,eligible.text
    assert eligible.json()["refundable_amount_minor"]==4200
    created=await browser.post("/commerce/orders/order-1/aftersales?buyer_id=buyer-1",json=application())
    assert created.status_code==200,created.text
    assert calls[-1]=={"op":"create_aftersale","buyer_id":"buyer-1","session_id":"session-1","params":{"order_id":"order-1",**{k:v for k,v in application().items() if k!="session_id"}}}
    assert (await browser.get("/commerce/orders/order-1/aftersales?buyer_id=buyer-1&offset=0&limit=20")).json()["total"]==1
    assert calls[-1]["op"]=="list_aftersales"
    assert (await browser.get("/commerce/aftersales/case-1?buyer_id=buyer-1")).status_code==200
    assert calls[-1]["op"]=="get_aftersale"
    body={"request_id":"withdraw-once","session_id":"session-1","expected_revision":1}
    assert (await browser.post("/commerce/aftersales/case-1/withdraw?buyer_id=buyer-1",json=body)).status_code==200
    assert calls[-1]["params"]=={"case_id":"case-1","request_id":"withdraw-once","expected_revision":1}
    assert (await browser.post("/commerce/aftersales/case-1/return-shipment?buyer_id=buyer-1",json={**body,"carrier":"合成承运商","tracking_no":"RETURN-TEST-1"})).status_code==200
    assert calls[-1]["params"]["tracking_no"]=="RETURN-TEST-1"


@pytest.mark.parametrize("extra",[{"status":"COMPLETED"},{"approved":True},{"outcome":"success"},{"buyer_id":"other"},{"amount_minor":1}])
async def test_buyer_cannot_self_approve_or_supply_authoritative_refund_result(aftersale_bff,extra):
    browser,calls,_=aftersale_bff
    response=await browser.post("/commerce/orders/order-1/aftersales?buyer_id=buyer-1",json=application(**extra))
    assert response.status_code==422
    assert not calls


async def test_aftersale_rejects_forged_buyer_foreign_session_and_invalid_lines(aftersale_bff):
    browser,calls,sessions=aftersale_bff
    await sessions.assert_owner("foreign-session","buyer-2",create=True)
    assert (await browser.post("/commerce/orders/order-1/aftersales?buyer_id=buyer-2",json=application())).status_code==403
    assert (await browser.post("/commerce/orders/order-1/aftersales?buyer_id=buyer-1",json=application(session_id="foreign-session"))).status_code==403
    for lines in [[],[{"line_id":"line-1","quantity":True,"amount_minor":1}],[{"line_id":"line-1","quantity":1,"amount_minor":-1}]]:
        assert (await browser.post("/commerce/orders/order-1/aftersales?buyer_id=buyer-1",json=application(lines=lines))).status_code==422
    assert not calls
