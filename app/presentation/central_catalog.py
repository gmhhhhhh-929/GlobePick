"""商品详情刷新统一交易中心报价；浏览器不接触服务凭据。"""
from fastapi import HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.domain.order.ports.trade_store import TradeStoreError
from app.presentation.confirmations import confirmation_error
from app.presentation.identity import require_buyer


class OfferReference(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    product_id: str = Field(min_length=1, max_length=128)
    sku_id: str = Field(min_length=1, max_length=128)


class OfferRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[OfferReference] = Field(min_length=1, max_length=200)


def register_offer_routes(api, get_store):
    @api.post("/commerce/offers")
    async def offers(request: Request, body: OfferRequest, buyer_id: str = Query(min_length=1)):
        await require_buyer(request, buyer_id)
        store = get_store()
        if not getattr(store, "remote", False):
            raise HTTPException(503, "统一报价服务尚未就绪")
        try:
            return {"items": await store.get_offers([item.model_dump() for item in body.items])}
        except TradeStoreError as error:
            raise confirmation_error(error) from error
