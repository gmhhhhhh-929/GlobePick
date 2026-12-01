"""人工模拟付款 BFF：只传身份和服务端凭证，拒绝自报金额或支付结果。"""
import json

import httpx
import pytest
from fastapi import FastAPI

from app.infrastructure.central_commerce import CommerceClient, RemoteTradeStore
from app.infrastructure.identity import IdentityPolicy
from app.infrastructure.persistence.json_file_stores import JsonFileSessionStore


POLICY = IdentityPolicy(mode="hmac", secret="synthetic-payment-session-secret-at-least-32-bytes")


@pytest.fixture
async def payment_bff(tmp_path):
    from app.presentation.central_payments import register_payment_routes
    calls = []
    payment = {"payment_id": "payment-1", "order_id": "order-1", "buyer_id": "buyer-1", "provider": "MOCK",
        "is_mock": True, "status": "REQUIRES_CONFIRMATION", "amount_minor": 4200, "currency": "CNY", "attempt_count": 0}
    def handler(request):
        body = json.loads(request.content); calls.append(body)
        assert request.headers["authorization"] == "Bearer synthetic-gateway"
        assert set(body["params"]) <= {"request_id", "order_id", "payment_id"}
        result = {"payment": payment, "order": {"order_id": "order-1", "payment_status": "UNPAID"}}
        if body["op"] == "prepare_payment": result["confirmation_required"] = True
        if body["op"] == "list_payments": result = {"payments": [payment]}
        return httpx.Response(200, json={"result": result})
    central = CommerceClient("https://central.test", "synthetic-gateway", transport=httpx.MockTransport(handler))
    store = RemoteTradeStore(central); sessions = JsonFileSessionStore(tmp_path)
    app = FastAPI(); app.state.identity_policy = POLICY; app.state.session_store = sessions
    register_payment_routes(app, lambda: store)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://globex.test",
        headers={"Authorization": "Bearer " + POLICY.issue("buyer-1")}) as browser:
        yield browser, calls, sessions
    await central.close(); await sessions.close()


async def test_manual_payment_prepare_confirm_and_query_only_use_central_amount_and_owner(payment_bff):
    browser, calls, _ = payment_bff
    body = {"request_id": "prepare-once", "session_id": "session-1"}
    prepared = await browser.post("/commerce/orders/order-1/payments?buyer_id=buyer-1", json=body)
    assert prepared.status_code == 200, prepared.text
    assert prepared.json()["payment"]["amount_minor"] == 4200
    assert calls[-1] == {"op": "prepare_payment", "buyer_id": "buyer-1", "session_id": "session-1", "params": {"order_id": "order-1", "request_id": "prepare-once"}}
    confirmed = await browser.post("/commerce/payments/payment-1/confirm?buyer_id=buyer-1", json={**body, "request_id": "confirm-once"})
    assert confirmed.status_code == 200
    assert calls[-1]["params"] == {"payment_id": "payment-1", "request_id": "confirm-once"}
    assert (await browser.get("/commerce/payments/payment-1?buyer_id=buyer-1")).status_code == 200
    assert calls[-1]["op"] == "get_payment"
    assert (await browser.get("/commerce/orders/order-1/payments?buyer_id=buyer-1")).json()["payments"]
    assert calls[-1]["op"] == "list_payments"


@pytest.mark.parametrize("extra", [{"amount_minor": 1}, {"outcome": "success"}, {"status": "SUCCEEDED"}, {"buyer_id": "other"}, {"card_number": "not-real"}])
async def test_browser_cannot_submit_money_payment_result_or_real_payment_credentials(payment_bff, extra):
    browser, calls, _ = payment_bff
    response = await browser.post("/commerce/orders/order-1/payments?buyer_id=buyer-1",
        json={"request_id": "prepare-once", "session_id": "session-1", **extra})
    assert response.status_code == 422
    assert not calls


async def test_payment_route_rejects_forged_buyer_and_foreign_session_before_gateway_call(payment_bff):
    browser, calls, sessions = payment_bff
    await sessions.assert_owner("foreign-session", "buyer-2", create=True)
    forged = await browser.post("/commerce/orders/order-1/payments?buyer_id=buyer-2",
        json={"request_id": "forged", "session_id": "session-1"})
    assert forged.status_code == 403
    foreign = await browser.post("/commerce/orders/order-1/payments?buyer_id=buyer-1",
        json={"request_id": "foreign", "session_id": "foreign-session"})
    assert foreign.status_code == 403
    assert not calls
