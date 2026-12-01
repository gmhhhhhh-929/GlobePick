"""真实中央 ASGI → Globex 旧 HTTP → 商家视图，共用临时订单与库存事实。"""
from pathlib import Path
import sys
from types import SimpleNamespace

import httpx
import pytest


REPOSITORY_ROOT = Path(__file__).resolve().parents[1].parents[3]
sys.path[:0] = [str(REPOSITORY_ROOT / "公共工程/commerce-service"),
    str(REPOSITORY_ROOT / "项目实战-全球卖商家经营助手/线上版本/项目工程/voyager-agent/backend")]

from commerce_service.api import Settings, create_app
from commerce_service.database import CoreDatabase
from commerce_service.payments import MockPaymentProvider
from commerce_service.aftersales import MockRefundProvider
from app.infrastructure.central_commerce import CommerceClient, RemoteConfirmationService, RemoteTradeStore
from app.application.usecases.order_usecases import CancelOrderUseCase, QueryOrderUseCase
from app.infrastructure.eventbus import TradeEventBus


@pytest.fixture
async def ecosystem(tmp_path, monkeypatch, request):
    from app.presentation import server
    db = CoreDatabase(tmp_path / "central-only.sqlite3")
    with db.transaction("workspace-main") as repo:
        repo.save("shops",{"id":"sales-amazon","name":"合成Amazon销售店","platform":"Amazon","site":"US","externalId":"synthetic-sales-amazon","authorization":"已授权","paused":False,"currency":"CNY"})
        repo.save("products", {"id": "item-1", "name": "合成测试杯", "sku": "CUP",
            "sourceId": "P1001", "sourceSkuId": "P1001-S1", "salePrice": "42.00", "saleCurrency": "CNY",
            "salesShopIds": ["sales-amazon"], "stock": 3, "reserved": 0, "quarantined": 0})
    payment_config = getattr(request, "param", None)
    class CountingProvider(MockPaymentProvider):
        charges = 0
        queries = 0
        def charge(self, payment, attempt):
            self.charges += 1
            return super().charge(payment, attempt)
        def query(self, payment, attempt):
            self.queries += 1
            return super().query(payment, attempt)
    provider = CountingProvider(**((payment_config or {}).get("provider", {})))
    refund_provider=MockRefundProvider(**((payment_config or {}).get("refund_provider",{})))
    core = create_app(Settings(db.path, buyer_token="isolated-buyer-gateway", merchant_token="isolated-merchant-gateway",
        mock_payments_enabled=bool(payment_config and payment_config.get("enabled", True)),mock_refunds_enabled=bool(payment_config and payment_config.get("refunds",False))), db=db, payment_provider=provider,refund_provider=refund_provider)
    transport = httpx.ASGITransport(app=core)
    central = CommerceClient("https://central.test", "isolated-buyer-gateway", transport=transport)
    store = RemoteTradeStore(central); bus = TradeEventBus(); confirmations = RemoteConfirmationService(central, bus=bus)
    container = SimpleNamespace(confirmations=confirmations, trade_store=store, bus=bus, backplane=None,
        query_order=QueryOrderUseCase(store), cancel_order=CancelOrderUseCase(confirmations),
        startup=store.ready, shutdown=central.close, orchestrator=None, db_engine=None, trade_db_engine=None,
        settings=SimpleNamespace(llm_model="isolated-test", data_dir=tmp_path),
        semantic_cache=SimpleNamespace(enabled=False), cache=SimpleNamespace(enabled=False), task_queue=None)
    async def build_container(): return container
    monkeypatch.setattr(server, "build_container", build_container)
    bff = server.build_app()
    async with bff.router.lifespan_context(bff):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=bff), base_url="http://globex.test") as buyer:
            async with httpx.AsyncClient(transport=transport, base_url="https://central.test",
                headers={"Authorization": "Bearer isolated-merchant-gateway"}) as merchant:
                yield SimpleNamespace(db=db, buyer=buyer, merchant=merchant, store=store, provider=provider)


def prepare_payload():
    return {"buyer_id": "synthetic-buyer", "session_id": "synthetic-session", "request_id": "create-once",
        "items": [{"product_id": "P1001", "sku_id": "P1001-S1", "quantity": 2}],
        "shipping_address": {"recipient_name": "合成收件人", "country": "CN", "state": "上海", "city": "上海",
            "address_line": "合成测试地址", "postal_code": "200000", "phone": ""}}


async def resolve(buyer, envelope):
    confirmation = envelope["confirmation"]
    response = await buyer.post(f"/commerce/confirmations/{confirmation['confirmation_id']}/resolve", json={
        "buyer_id": "synthetic-buyer", "session_id": "synthetic-session",
        "snapshot_hash": confirmation["snapshot_hash"], "approved": True})
    assert response.status_code == 200, response.text
    return response.json()


async def test_one_canonical_order_across_buyer_confirm_merchant_list_retry_and_owner_isolation(ecosystem):
    env = ecosystem; body = prepare_payload()
    prepared = await env.buyer.post("/commerce/confirmations/orders", json=body)
    assert prepared.status_code == 200, prepared.text
    assert prepared.json()["confirmation"]["payload"]["total_amount_minor"] == 8400
    repeated = await env.buyer.post("/commerce/confirmations/orders", json=body)
    assert repeated.json()["confirmation"]["confirmation_id"] == prepared.json()["confirmation"]["confirmation_id"]
    with env.db.transaction("workspace-main") as repo:
        assert repo.all("orders") == [] and repo.get("products", "item-1")["reserved"] == 0
    approved = await resolve(env.buyer, prepared.json())
    assert await resolve(env.buyer, prepared.json()) == approved
    order = approved["order"]; order_id = order["order_id"]
    assert order["payment_status"] == "UNPAID" and order["fulfillment_status"] == "UNFULFILLED"
    assert order["total_amount_major"] == 84.0
    assert order["lines"][0]["unit_price_major"] == 42.0
    visible = await env.merchant.post("/v1/merchant/rpc", json={"op": "repo.all", "params": {"kind": "orders"}})
    assert visible.status_code == 200, visible.text
    assert [value["id"] for value in visible.json()["result"]] == [order_id]
    with env.db.transaction("workspace-main") as repo:
        assert repo.get("orders", order_id)["buyerId"] == "synthetic-buyer"
        assert repo.get("products", "item-1")["stock"] == 3
        assert repo.get("products", "item-1")["reserved"] == 2
        assert repo.conn.execute("SELECT count(*) FROM orders").fetchone()[0] == 1
        assert repo.conn.execute("SELECT count(*) FROM order_lines").fetchone()[0] == 1
        assert not repo.conn.execute("SELECT 1 FROM sqlite_master WHERE name='business_orders'").fetchone()
    listing = await env.buyer.get("/commerce/orders?buyer_id=synthetic-buyer")
    assert listing.json()["orders"][0]["order_id"] == order_id
    assert (await env.store.get_order(order_id, buyer_id="synthetic-buyer"))["order_id"] == order_id
    from app.application.tools.order_tools import build_query_order_tool
    from app.infrastructure.context import CommerceContext, CommerceContextSnapshot
    import json
    token = CommerceContext.set(CommerceContextSnapshot("synthetic-session", "synthetic-buyer", "zh-CN", "CNY"))
    try:
        answer = await build_query_order_tool(QueryOrderUseCase(env.store), TradeEventBus())(order_id=order_id)
        assert json.loads(answer.content[0].text)["order_id"] == order_id
    finally:
        CommerceContext.reset(token)
    foreign = await env.buyer.get(f"/commerce/orders/{order_id}?buyer_id=foreign-buyer")
    assert foreign.status_code in (403, 404)
    assert (await env.buyer.get("/commerce/orders?buyer_id=foreign-buyer")).json()["orders"] == []


async def test_central_cancellation_confirmation_keeps_existing_ui_contract_and_releases_reservation(ecosystem):
    env = ecosystem
    prepared = await env.buyer.post("/commerce/confirmations/orders", json=prepare_payload())
    approved = await resolve(env.buyer, prepared.json()); order_id = approved["order"]["order_id"]
    cancellation = await env.buyer.post(f"/commerce/orders/{order_id}/cancel", json={"buyer_id": "synthetic-buyer",
        "session_id": "synthetic-session", "request_id": "cancel-once", "reason": "合成测试取消"})
    assert cancellation.status_code == 200, cancellation.text
    payload = cancellation.json()["confirmation"]["payload"]
    assert payload["items"][0]["unit_price_minor"] == 4200
    assert payload["total_amount_minor"] == 8400 and payload["currency"] == "CNY"
    assert payload["shipping_address"]["recipient_name"] == "合成收件人"
    cancelled = await resolve(env.buyer, cancellation.json())
    assert cancelled["order"]["order_id"] == order_id and cancelled["order"]["status"] == "CANCELLED"
    assert await resolve(env.buyer, cancellation.json()) == cancelled
    with env.db.transaction("workspace-main") as repo:
        assert repo.get("products", "item-1")["stock"] == 3
        assert repo.get("products", "item-1")["reserved"] == 0
        assert len(repo.all("orders")) == 1


async def new_payment_order(env):
    prepared = await env.buyer.post("/commerce/confirmations/orders", json=prepare_payload())
    return (await resolve(env.buyer, prepared.json()))["order"]


async def prepare_payment(env, order_id, key="payment-prepare", buyer="synthetic-buyer"):
    return await env.buyer.post(f"/commerce/orders/{order_id}/payments?buyer_id={buyer}",
        json={"request_id": key, "session_id": "synthetic-session"})


async def confirm_payment(env, payment_id, key="payment-confirm", buyer="synthetic-buyer"):
    return await env.buyer.post(f"/commerce/payments/{payment_id}/confirm?buyer_id={buyer}",
        json={"request_id": key, "session_id": "synthetic-session"})


@pytest.mark.parametrize("ecosystem", [{"enabled": True}], indirect=True)
async def test_manual_mock_payment_uses_canonical_amount_then_merchant_ships_same_order_once(ecosystem):
    env=ecosystem;order=await new_payment_order(env);order_id=order["order_id"]
    prepared=await prepare_payment(env,order_id)
    assert prepared.status_code==200,prepared.text
    payment=prepared.json()["payment"]
    assert payment["amount_minor"]==8400 and payment["provider"]=="MOCK" and payment["is_mock"] is True
    assert prepared.json()["order"]["payment_status"]=="UNPAID" and env.provider.charges==0
    repeated=await prepare_payment(env,order_id)
    assert repeated.json()["payment"]["payment_id"]==payment["payment_id"]
    paid_response=await confirm_payment(env,payment["payment_id"])
    assert paid_response.status_code==200,paid_response.text
    paid=paid_response.json()
    assert paid["order"]["order_id"]==order_id and paid["order"]["payment_status"]=="PAID"
    assert paid["order"]["payment_is_mock"] is True and paid["order"]["payment_provider"]=="MOCK"
    assert paid["order"]["can_cancel"] is False
    assert (await confirm_payment(env,payment["payment_id"])).json()["payment"]["payment_id"]==payment["payment_id"]
    assert env.provider.charges==1
    with env.db.transaction("workspace-main") as repo:
        assert repo.get("products","item-1")["stock"]==3 and repo.get("products","item-1")["reserved"]==2
        assert repo.conn.execute("SELECT count(*) FROM payment_intents").fetchone()[0]==1
        assert repo.conn.execute("SELECT count(*) FROM payment_attempts").fetchone()[0]==1
    from app.application.tools.order_tools import build_query_order_tool
    from app.infrastructure.context import CommerceContext,CommerceContextSnapshot
    import json
    token=CommerceContext.set(CommerceContextSnapshot("synthetic-session","synthetic-buyer","zh-CN","CNY"))
    try:
        result=await build_query_order_tool(QueryOrderUseCase(env.store),TradeEventBus())(order_id=order_id)
        tool_order=json.loads(result.content[0].text)
        assert tool_order["payment_is_mock"] is True and tool_order["payment_provider"]=="MOCK"
    finally:CommerceContext.reset(token)
    cancelled=await env.buyer.post(f"/commerce/orders/{order_id}/cancel",json={"buyer_id":"synthetic-buyer","session_id":"synthetic-session","request_id":"after-paid-cancel","reason":"合成取消"})
    assert cancelled.status_code==409
    merchant=(await env.merchant.post("/v1/merchant/rpc",json={"op":"repo.get","params":{"kind":"orders","id":order_id}})).json()["result"]
    assert merchant["paymentStatus"]=="已支付" and merchant["paymentIsMock"] is True
    preview=await env.merchant.post("/v1/merchant/rpc",json={"op":"preview","params":{"action":"orders.ship","payload":{"id":order_id,"expectedRevision":merchant["revision"],"carrier":"UPS","trackingNo":"MOCK-SHIP-TEST-1"}}})
    assert preview.status_code==200,preview.text
    plan=preview.json()["result"]
    shipped=await env.merchant.post("/v1/merchant/rpc",json={"op":"confirm","params":{"id":plan["id"],"idempotency_key":"synthetic-ship-once"}})
    assert shipped.status_code==200,shipped.text
    await env.merchant.post("/v1/merchant/rpc",json={"op":"confirm","params":{"id":plan["id"],"idempotency_key":"synthetic-ship-repeat"}})
    visible=(await env.buyer.get(f"/commerce/orders/{order_id}?buyer_id=synthetic-buyer")).json()
    assert visible["fulfillment_status"]=="SHIPPED" and visible["payment_is_mock"] is True
    with env.db.transaction("workspace-main") as repo:
        assert repo.get("products","item-1")["stock"]==1 and repo.get("products","item-1")["reserved"]==0
        assert len([movement for movement in repo.all("movements") if movement["type"]=="销售出库"])==1


@pytest.mark.parametrize("ecosystem", [{"provider":{"outcome":"failure"}}], indirect=True)
async def test_failed_mock_payment_retries_same_payment_with_new_key_and_rejects_other_buyer(ecosystem):
    env=ecosystem;order=await new_payment_order(env);payment=(await prepare_payment(env,order["order_id"])).json()["payment"]
    failure=await confirm_payment(env,payment["payment_id"])
    assert failure.status_code==200 and failure.json()["payment"]["status"]=="FAILED"
    assert failure.json()["order"]["payment_status"]=="UNPAID"
    assert (await confirm_payment(env,payment["payment_id"])).json()["payment"]["status"]=="FAILED" and env.provider.charges==1
    for method,path,body in [("GET",f"/commerce/payments/{payment['payment_id']}?buyer_id=foreign",None),
        ("GET",f"/commerce/orders/{order['order_id']}/payments?buyer_id=foreign",None),
        ("POST",f"/commerce/payments/{payment['payment_id']}/confirm?buyer_id=foreign",{"request_id":"foreign","session_id":"foreign-session"})]:
        response=await env.buyer.request(method,path,json=body)
        assert response.status_code in (403,404)
    env.provider.outcome="success"
    success=await confirm_payment(env,payment["payment_id"],key="retry-failure")
    assert success.json()["payment"]["payment_id"]==payment["payment_id"]
    assert success.json()["payment"]["status"]=="SUCCEEDED" and success.json()["payment"]["attempt_count"]==2
    assert env.provider.charges==2


@pytest.mark.parametrize("ecosystem", [{"provider":{"outcome":"pending","query_outcome":"success"}}], indirect=True)
async def test_processing_payment_only_queries_existing_attempt_and_blocks_cancel(ecosystem):
    env=ecosystem;order=await new_payment_order(env);payment=(await prepare_payment(env,order["order_id"])).json()["payment"]
    pending=await confirm_payment(env,payment["payment_id"])
    assert pending.json()["payment"]["status"]=="PROCESSING"
    assert pending.json()["order"]["can_pay"] is False and pending.json()["order"]["payment_block_code"]=="PAYMENT_PROCESSING"
    repeated=await confirm_payment(env,payment["payment_id"])
    assert repeated.json()["payment"]["status"]=="PROCESSING" and env.provider.charges==1
    cancellation=await env.buyer.post(f"/commerce/orders/{order['order_id']}/cancel",json={"buyer_id":"synthetic-buyer","session_id":"synthetic-session","request_id":"pending-cancel","reason":"合成取消"})
    assert cancellation.status_code==409
    result=await env.buyer.get(f"/commerce/payments/{payment['payment_id']}?buyer_id=synthetic-buyer")
    assert result.json()["payment"]["status"]=="SUCCEEDED" and result.json()["order"]["payment_status"]=="PAID"
    assert env.provider.charges==1 and env.provider.queries==1


@pytest.mark.parametrize("ecosystem", [{"enabled": True}], indirect=True)
async def test_legacy_unreconciled_order_cannot_be_paid_and_browser_cannot_supply_outcome(ecosystem):
    env=ecosystem;order=await new_payment_order(env)
    with env.db.transaction("workspace-main") as repo:
        value=repo.get("orders",order["order_id"]);value.update(migrationHold="合成库存待核对",inventoryReservationStatus="pending_reconciliation");repo.save("orders",value)
    response=await prepare_payment(env,order["order_id"])
    assert response.status_code==409 and response.json()["detail"]["code"]=="INVENTORY_RECONCILIATION_REQUIRED"
    malicious=await env.buyer.post(f"/commerce/orders/{order['order_id']}/payments?buyer_id=synthetic-buyer",json={"request_id":"forge","session_id":"synthetic-session","amount_minor":1,"outcome":"success"})
    assert malicious.status_code==422
    assert env.provider.charges==0


async def test_mock_payment_disabled_is_not_silently_enabled_by_buyer_request(ecosystem):
    env=ecosystem;order=await new_payment_order(env)
    response=await prepare_payment(env,order["order_id"])
    assert response.status_code==409 and response.json()["detail"]["code"]=="MOCK_PAYMENT_DISABLED"
    assert env.provider.charges==0


async def paid_aftersale_order(env,shipped=False):
    order=await new_payment_order(env)
    prepared=await prepare_payment(env,order["order_id"])
    paid=await confirm_payment(env,prepared.json()["payment"]["payment_id"])
    assert paid.status_code==200,paid.text
    if shipped:
        merchant=(await env.merchant.post("/v1/merchant/rpc",json={"op":"repo.get","params":{"kind":"orders","id":order["order_id"]}})).json()["result"]
        preview=await env.merchant.post("/v1/merchant/rpc",json={"op":"preview","params":{"action":"orders.ship","payload":{"id":order["order_id"],"expectedRevision":merchant["revision"],"carrier":"UPS","trackingNo":"SYNTHETIC-OUT-1"}}})
        assert preview.status_code==200,preview.text
        done=await env.merchant.post("/v1/merchant/rpc",json={"op":"confirm","params":{"id":preview.json()["result"]["id"],"idempotency_key":"ship-before-return"}})
        assert done.status_code==200,done.text
    return (await env.buyer.get(f"/commerce/orders/{order['order_id']}?buyer_id=synthetic-buyer")).json()


async def apply_aftersale(env,order,kind="CANCEL_REFUND",qty=1,amount=4200,key="apply-once",units=None):
    eligible=await env.buyer.get(f"/commerce/orders/{order['order_id']}/aftersales/eligibility?buyer_id=synthetic-buyer")
    assert eligible.status_code==200,eligible.text
    data=eligible.json();line=data["lines"][0]
    body={"request_id":key,"session_id":"synthetic-session","expected_order_revision":data["order_revision"],"kind":kind,"lines":[{"line_id":line["line_id"],"quantity":qty,"amount_minor":amount}],"reason":"合成售后核对"}
    if units is not None:body["lines"][0]["unit_indices"]=units
    response=await env.buyer.post(f"/commerce/orders/{order['order_id']}/aftersales?buyer_id=synthetic-buyer",json=body)
    assert response.status_code==200,response.text
    return response.json()["case"],body


async def merchant_aftersale(env,case,action="APPROVE",**kwargs):
    preview=await env.merchant.post("/v1/merchant/rpc",json={"op":"aftersales.preview","params":{"case_id":case["case_id"],"expected_revision":case["revision"],"action":action,**kwargs}})
    assert preview.status_code==200,preview.text
    body={"op":"aftersales.confirm","params":{"preview_id":preview.json()["result"]["preview_id"],"request_id":"merchant-"+preview.json()["result"]["preview_id"]}}
    response=await env.merchant.post("/v1/merchant/rpc",json=body)
    assert response.status_code==200,response.text
    return response.json()["result"]["case"],body


@pytest.mark.parametrize("ecosystem", [{"enabled":True,"refunds":True}],indirect=True)
async def test_buyer_bff_partial_cancel_refund_is_same_canonical_order_and_query_tool_preserves_mock_facts(ecosystem):
    env=ecosystem;order=await paid_aftersale_order(env);case,body=await apply_aftersale(env,order,units=[1])
    repeated=await env.buyer.post(f"/commerce/orders/{order['order_id']}/aftersales?buyer_id=synthetic-buyer",json=body)
    assert repeated.json()["case"]["case_id"]==case["case_id"]
    for path in [f"/aftersales/{case['case_id']}",f"/orders/{order['order_id']}/aftersales",f"/orders/{order['order_id']}/aftersales/eligibility"]:
        assert (await env.buyer.get("/commerce"+path+"?buyer_id=other-buyer")).status_code in {403,404}
    done,confirm=await merchant_aftersale(env,case)
    assert done["status"]=="COMPLETED" and done["is_mock"] is True
    assert (await env.merchant.post("/v1/merchant/rpc",json=confirm)).status_code==200
    actual=(await env.buyer.get(f"/commerce/orders/{order['order_id']}?buyer_id=synthetic-buyer")).json()
    assert actual["order_id"]==order["order_id"] and actual["payment_status"]=="PAID" and actual["payment_is_mock"] is True
    assert actual["refund_summary"]["refunded_amount_minor"]==4200 and actual["refund_summary"]["refund_status"]=="PARTIAL"
    assert actual["aftersales"][0]["case_id"]==case["case_id"]
    with env.db.transaction("workspace-main") as repo:
        assert repo.get("products","item-1")["stock"]==3 and repo.get("products","item-1")["reserved"]==1
        assert repo.conn.execute("SELECT count(*) FROM commerce_refund_transactions WHERE status='SUCCEEDED'").fetchone()[0]==1
    from app.application.tools.order_tools import build_query_order_tool
    from app.infrastructure.context import CommerceContext,CommerceContextSnapshot
    import json
    token=CommerceContext.set(CommerceContextSnapshot("synthetic-session","synthetic-buyer","zh-CN","CNY"))
    try:
        result=await build_query_order_tool(QueryOrderUseCase(env.store),TradeEventBus())(order_id=order["order_id"])
        snapshot=json.loads(result.content[0].text)
        assert snapshot["refund_summary"]["refunded_amount_minor"]==4200 and snapshot["aftersales"][0]["is_mock"] is True
    finally:CommerceContext.reset(token)


@pytest.mark.parametrize("ecosystem", [{"enabled":True,"refunds":True}],indirect=True)
async def test_buyer_bff_return_shipment_then_merchant_receipt_keeps_one_case_and_returns_only_received_stock(ecosystem):
    env=ecosystem;order=await paid_aftersale_order(env,shipped=True);case,_=await apply_aftersale(env,order,kind="RETURN_REFUND",units=[0])
    approved,_=await merchant_aftersale(env,case)
    assert approved["status"]=="AWAITING_RETURN" and "SUBMIT_RETURN_SHIPMENT" in approved["allowed_actions"]
    body={"request_id":"return-shipment-once","session_id":"synthetic-session","expected_revision":approved["revision"],"carrier":"合成退货快递","tracking_no":"SYNTHETIC-RETURN-1"}
    response=await env.buyer.post(f"/commerce/aftersales/{case['case_id']}/return-shipment?buyer_id=synthetic-buyer",json=body)
    assert response.status_code==200,response.text
    transit=response.json()["case"];assert transit["status"]=="RETURN_IN_TRANSIT"
    assert (await env.buyer.post(f"/commerce/aftersales/{case['case_id']}/return-shipment?buyer_id=synthetic-buyer",json=body)).json()["case"]["case_id"]==case["case_id"]
    receipt,_=await merchant_aftersale(env,transit,"RECEIVE",receipt_lines=[{"line_id":case["lines"][0]["line_id"],"sellable_quantity":0,"quarantine_quantity":1}],evidence="合成退货验收记录")
    assert receipt["status"]=="COMPLETED"
    visible=(await env.buyer.get(f"/commerce/aftersales/{case['case_id']}?buyer_id=synthetic-buyer")).json()["case"]
    assert visible["return_shipment"]["tracking_no"]=="SYNTHETIC-RETURN-1"
    with env.db.transaction("workspace-main") as repo:
        product=repo.get("products","item-1");assert product["stock"]==1 and product["quarantined"]==1 and product["reserved"]==0
        assert repo.get("orders",order["order_id"])["lines"][0]["returned"]==1


@pytest.mark.parametrize("ecosystem", [{"enabled":True,"refunds":True,"refund_provider":{"outcome":"pending","query_outcome":"success"}}],indirect=True)
async def test_buyer_bff_queries_processing_amount_only_refund_without_new_attempt_or_quantity_effect(ecosystem):
    env=ecosystem;order=await paid_aftersale_order(env,shipped=True);case,_=await apply_aftersale(env,order,kind="REFUND_ONLY",qty=0,amount=1000)
    pending,_=await merchant_aftersale(env,case)
    assert pending["status"]=="REFUND_PROCESSING"
    done=(await env.buyer.get(f"/commerce/aftersales/{case['case_id']}?buyer_id=synthetic-buyer")).json()["case"]
    assert done["status"]=="COMPLETED" and done["refund_attempt_count"]==1
    again=(await env.buyer.get(f"/commerce/aftersales/{case['case_id']}?buyer_id=synthetic-buyer")).json()["case"]
    assert again["refund_attempt_count"]==1
    with env.db.transaction("workspace-main") as repo:
        assert repo.get("products","item-1")["stock"]==1 and repo.get("products","item-1")["reserved"]==0
        assert repo.get("orders",order["order_id"])["lines"][0]["returned"]==0


@pytest.mark.parametrize("ecosystem", [{"enabled":True,"refunds":True}],indirect=True)
async def test_buyer_bff_withdraws_only_allowed_case_and_restores_quota_without_refund(ecosystem):
    env=ecosystem;order=await paid_aftersale_order(env);case,_=await apply_aftersale(env,order)
    request={"request_id":"withdraw-once","session_id":"synthetic-session","expected_revision":case["revision"]}
    response=await env.buyer.post(f"/commerce/aftersales/{case['case_id']}/withdraw?buyer_id=synthetic-buyer",json=request)
    assert response.status_code==200,response.text
    assert response.json()["case"]["status"]=="WITHDRAWN"
    eligibility=(await env.buyer.get(f"/commerce/orders/{order['order_id']}/aftersales/eligibility?buyer_id=synthetic-buyer")).json()
    assert eligibility["refundable_amount_minor"]==8400 and eligibility["reserved_amount_minor"]==0
    with env.db.transaction("workspace-main") as repo:
        assert repo.get("products","item-1")["reserved"]==2
        assert repo.conn.execute("SELECT count(*) FROM commerce_refund_transactions").fetchone()[0]==0


@pytest.mark.parametrize("ecosystem", [{"enabled":True}],indirect=True)
async def test_checkout_uses_explicit_real_sales_shop_and_deadline_starts_at_canonical_payment(ecosystem):
    from datetime import datetime,timedelta
    env=ecosystem
    with env.db.transaction("workspace-main") as repo:
        repo.save("shops",{"id":"sales-shopee","name":"合成Shopee销售店","platform":"Shopee","site":"SG","externalId":"synthetic-sales-shopee","authorization":"已授权","paused":False,"currency":"CNY"})
        product=repo.get("products","item-1");repo.save("products",{**product,"salesShopIds":["sales-amazon","sales-shopee"]})
    offers=await env.buyer.post("/commerce/offers?buyer_id=synthetic-buyer",json={"items":[{"product_id":"P1001","sku_id":"P1001-S1"}]})
    assert offers.status_code==200,offers.text
    assert {channel["shop_id"] for channel in offers.json()["items"][0]["sales_channels"]}=={"sales-amazon","sales-shopee"}
    missing=await env.buyer.post("/commerce/confirmations/orders",json=prepare_payload())
    assert missing.status_code==409,missing.text
    assert missing.json()["detail"]["code"]=="SALES_CHANNEL_REQUIRED"
    assert len(missing.json()["detail"]["details"]["sales_channels"])==2
    selected=await env.buyer.post("/commerce/confirmations/orders",json={**prepare_payload(),"shop_id":"sales-shopee","request_id":"choose-shopee"})
    assert selected.status_code==200,selected.text
    frozen=selected.json()["confirmation"]["payload"]["sales_channel"]
    assert frozen["shop_id"]=="sales-shopee" and frozen["platform"]=="Shopee"
    created=(await resolve(env.buyer,selected.json()))["order"]
    assert created["shop_id"]=="sales-shopee" and created["platform"]=="Shopee" and created["shop"]=="合成Shopee销售店"
    assert created["channel_mode"]=="LOCAL_MOCK_ORDER" and created["shipping_deadline"] is None
    prepared=await prepare_payment(env,created["order_id"]);paid=await confirm_payment(env,prepared.json()["payment"]["payment_id"])
    actual=paid.json()["order"]
    assert datetime.fromisoformat(actual["shipping_deadline"])-datetime.fromisoformat(actual["paid_at"])==timedelta(hours=24)
    assert actual["dispatch_within_hours"]==24
    repeated=(await confirm_payment(env,prepared.json()["payment"]["payment_id"])).json()["order"]
    assert repeated["paid_at"]==actual["paid_at"] and repeated["shipping_deadline"]==actual["shipping_deadline"]
    merchant=(await env.merchant.post("/v1/merchant/rpc",json={"op":"repo.get","params":{"kind":"orders","id":actual["order_id"]}})).json()["result"]
    assert merchant["shopId"]=="sales-shopee" and merchant["platform"]=="Shopee" and merchant["deadline"]==actual["shipping_deadline"]


async def test_changed_sales_channel_must_reconfirm_without_creating_or_reserving_order(ecosystem):
    env=ecosystem
    prepared=await env.buyer.post("/commerce/confirmations/orders",json={**prepare_payload(),"shop_id":"sales-amazon"})
    assert prepared.status_code==200,prepared.text
    with env.db.transaction("workspace-main") as repo:
        shop=repo.get("shops","sales-amazon");repo.save("shops",{**shop,"name":"更新后的合成店名"})
    confirmation=prepared.json()["confirmation"]
    response=await env.buyer.post(f"/commerce/confirmations/{confirmation['confirmation_id']}/resolve",json={"buyer_id":"synthetic-buyer","session_id":"synthetic-session","snapshot_hash":confirmation["snapshot_hash"],"approved":True})
    assert response.status_code==409,response.text
    assert response.json()["detail"]["code"]=="SALES_CHANNEL_CHANGED"
    with env.db.transaction("workspace-main") as repo:
        assert repo.all("orders")==[] and repo.get("products","item-1")["reserved"]==0
