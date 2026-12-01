"""买家人工模拟付款入口；金额和结果由中央服务提供，不注册为模型工具。"""
from fastapi import HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.domain.order.ports.trade_store import TradeStoreError
from app.presentation.confirmations import confirmation_error
from app.presentation.identity import require_buyer, require_session


class PaymentAction(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: str = Field(min_length=1, max_length=128)
    session_id: str = Field(min_length=1, max_length=128)


def register_payment_routes(api, get_store):
    async def call(op, buyer, params, session=""):
        store = get_store()
        if not getattr(store, "remote", False):
            raise HTTPException(503, "统一付款服务尚未就绪")
        try:
            return await store.client.rpc(op, buyer, session, params)
        except TradeStoreError as error:
            raise confirmation_error(error) from error

    @api.post("/commerce/orders/{order_id}/payments")
    async def prepare(order_id: str, request: Request, body: PaymentAction, buyer_id: str = Query(min_length=1)):
        buyer = await require_buyer(request, buyer_id)
        await require_session(request, buyer, body.session_id, create=True)
        return await call("prepare_payment", buyer, {"order_id": order_id, "request_id": body.request_id}, body.session_id)

    @api.post("/commerce/payments/{payment_id}/confirm")
    async def confirm(payment_id: str, request: Request, body: PaymentAction, buyer_id: str = Query(min_length=1)):
        buyer = await require_buyer(request, buyer_id)
        await require_session(request, buyer, body.session_id, create=True)
        return await call("confirm_payment", buyer, {"payment_id": payment_id, "request_id": body.request_id}, body.session_id)

    @api.get("/commerce/payments/{payment_id}")
    async def payment(payment_id: str, request: Request, buyer_id: str = Query(min_length=1)):
        buyer = await require_buyer(request, buyer_id)
        return await call("get_payment", buyer, {"payment_id": payment_id})

    @api.get("/commerce/orders/{order_id}/payments")
    async def payments(order_id: str, request: Request, buyer_id: str = Query(min_length=1)):
        buyer = await require_buyer(request, buyer_id)
        return await call("list_payments", buyer, {"order_id": order_id})
