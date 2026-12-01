"""买家人工售后入口；额度、库存与退款回执均由统一交易中心核定。"""
from typing import Annotated, Literal

from fastapi import HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.domain.order.ports.trade_store import TradeStoreError
from app.presentation.confirmations import confirmation_error
from app.presentation.identity import require_buyer, require_session

Identifier = Annotated[str, Field(min_length=1, max_length=128)]
Revision = Annotated[StrictInt, Field(ge=1)]


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: Identifier
    session_id: Identifier


class RefundLine(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    line_id: Identifier
    quantity: Annotated[StrictInt, Field(ge=0)]
    amount_minor: Annotated[StrictInt, Field(gt=0)]
    unit_indices: list[Annotated[StrictInt, Field(ge=0)]] | None = None


class Application(Action):
    expected_order_revision: Revision
    kind: Literal["CANCEL_REFUND", "REFUND_ONLY", "RETURN_REFUND"]
    lines: list[RefundLine] = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=1000)


class Withdrawal(Action):
    expected_revision: Revision
    reason: str | None = Field(default=None, max_length=1000)


class ReturnShipment(Action):
    expected_revision: Revision
    carrier: str = Field(min_length=1, max_length=100)
    tracking_no: str = Field(min_length=1, max_length=128)


def register_aftersale_routes(api, get_store):
    async def call(op, buyer, params, session=""):
        store=get_store()
        if not getattr(store,"remote",False): raise HTTPException(503,"统一售后服务尚未就绪")
        try: return await store.client.rpc(op,buyer,session,params)
        except TradeStoreError as error: raise confirmation_error(error) from error

    async def mutation(op, request, buyer_id, body, params):
        buyer=await require_buyer(request,buyer_id)
        await require_session(request,buyer,body.session_id,create=True)
        return await call(op,buyer,{**params,**body.model_dump(exclude={"session_id"},exclude_none=True)},body.session_id)

    @api.get("/commerce/orders/{order_id}/aftersales/eligibility")
    async def eligibility(order_id:str,request:Request,buyer_id:str=Query(min_length=1)):
        return await call("get_aftersale_eligibility",await require_buyer(request,buyer_id),{"order_id":order_id})

    @api.get("/commerce/orders/{order_id}/aftersales")
    async def listing(order_id:str,request:Request,buyer_id:str=Query(min_length=1),offset:int=Query(0,ge=0),limit:int=Query(20,ge=1,le=100)):
        return await call("list_aftersales",await require_buyer(request,buyer_id),{"order_id":order_id,"offset":offset,"limit":limit})

    @api.post("/commerce/orders/{order_id}/aftersales")
    async def create(order_id:str,request:Request,body:Application,buyer_id:str=Query(min_length=1)):
        return await mutation("create_aftersale",request,buyer_id,body,{"order_id":order_id})

    @api.get("/commerce/aftersales/{case_id}")
    async def detail(case_id:str,request:Request,buyer_id:str=Query(min_length=1)):
        return await call("get_aftersale",await require_buyer(request,buyer_id),{"case_id":case_id})

    @api.post("/commerce/aftersales/{case_id}/withdraw")
    async def withdraw(case_id:str,request:Request,body:Withdrawal,buyer_id:str=Query(min_length=1)):
        return await mutation("withdraw_aftersale",request,buyer_id,body,{"case_id":case_id})

    @api.post("/commerce/aftersales/{case_id}/return-shipment")
    async def shipment(case_id:str,request:Request,body:ReturnShipment,buyer_id:str=Query(min_length=1)):
        return await mutation("submit_return_shipment",request,buyer_id,body,{"case_id":case_id})
