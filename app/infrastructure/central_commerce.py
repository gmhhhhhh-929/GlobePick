"""受信后端网关连接统一交易中心；订单、报价与库存均不在本进程回退。"""
from __future__ import annotations

import asyncio
from dataclasses import asdict
import hashlib
import json
import logging
import uuid

from commerce.sdk import AsyncClient as SDKClient, CommerceError as SDKError

from app.domain.order.ports.trade_store import TradeStoreError


class CommerceError(TradeStoreError):
    def __init__(self, code: str, message: str, status: int = 503, details: dict | list | None = None) -> None:
        self.http_status = status
        self.details = details
        super().__init__(code, message)


class CommerceClient:
    """保留G错误与买家结果合同，网络边界由公共SDK负责。"""
    def __init__(self, base_url: str, token: str, *, transport=None) -> None:
        try:
            self._sdk=SDKClient(base_url,token,transport=transport,timeout=20.0,max_response_bytes=8*1024*1024)
        except SDKError as error:
            raise ValueError(error.message) from None

    async def rpc(self, op: str, buyer_id: str, session_id: str = "", params: dict | None = None):
        try:
            result=await self._sdk.buyer_rpc(op,buyer_id=buyer_id,session_id=session_id,params=params)
        except SDKError as error:
            raise CommerceError(error.code,error.message,error.status_code,error.details) from None
        if not isinstance(result,dict):
            raise CommerceError("COMMERCE_INVALID_RESPONSE","交易中心回执缺少买家权威结果",502)
        return result

    async def close(self):
        await self._sdk.aclose()


class RemoteConfirmationService:
    remote = True

    def __init__(self, client: CommerceClient, *, bus=None):
        self.client, self._bus = client, bus
        self._pending: dict[str, str] = {}

    def _request_id(self, op, buyer, session, params, supplied=None):
        if supplied is not None:
            if not isinstance(supplied, str) or not 1 <= len(supplied.strip()) <= 128:
                raise ValueError("请求标识无效")
            return supplied
        key = hashlib.sha256(json.dumps([op, buyer, session, params], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        # 结果未知时保留原键；同一进程重试不能生成第二项交易动作。
        return self._pending.setdefault(key, "globex-" + uuid.uuid4().hex)

    async def _prepare(self, op, buyer, session, params, request_id=None):
        params = dict(params)
        params["request_id"] = self._request_id(op, buyer, session, params, request_id)
        result = await self.client.rpc(op, buyer, session, params)
        if request_id is None:
            self._pending = {key: value for key, value in self._pending.items() if value != params["request_id"]}
        self._publish(session, "confirmation.required", result)
        return result

    def _publish(self, session, event, result):
        if self._bus is not None and isinstance(result.get("confirmation"), dict):
            try:
                self._bus.publish(session, event, {"confirmation": result["confirmation"]})
            except Exception:
                # 已提交的中央交易不因本地通知失败而改报失败，可通过原凭证刷新。
                logging.getLogger(__name__).warning("中央确认已返回，本地通知未送达；可刷新确认状态")

    async def prepare_order(self, buyer_id, session_id, items, shipping_address, *, request_id=None, shop_id=None):
        return await self._prepare("prepare_order", buyer_id, session_id,
            {"items": [asdict(item) for item in items], "shipping_address": asdict(shipping_address), **({"shop_id":shop_id} if shop_id is not None else {})}, request_id)

    async def prepare_cancel(self, buyer_id, session_id, order_id, reason, *, request_id=None):
        return await self._prepare("prepare_cancel", buyer_id, session_id,
            {"order_id": order_id, "reason": reason}, request_id)

    async def resolve(self, confirmation_id, buyer_id, session_id, snapshot_hash, approved):
        if type(approved) is not bool: raise ValueError("确认决定必须为布尔值")
        result = await self.client.rpc("resolve_confirmation", buyer_id, session_id,
            {"confirmation_id": confirmation_id, "snapshot_hash": snapshot_hash, "approved": approved})
        self._publish(session_id, "confirmation.resolved", result)
        return result

    async def get(self, confirmation_id, buyer_id, session_id):
        return await self.client.rpc("get_confirmation", buyer_id, session_id, {"confirmation_id": confirmation_id})

    async def list(self, buyer_id, session_id, limit=20):
        return await self.client.rpc("list_confirmations", buyer_id, session_id, {"limit": limit})

    async def agent_state(self, buyer_id, session_id):
        return await self.client.rpc("agent_state", buyer_id, session_id)


class RemoteTradeStore:
    remote = True

    def __init__(self, client: CommerceClient):
        self.client = client

    async def ready(self):
        await self.get_inventory([])

    async def initialize_inventory(self, products):
        raise CommerceError("COMMERCE_SEED_FORBIDDEN", "统一交易模式禁止用目录种子初始化库存", 409)

    async def get_inventory(self, sku_ids=None):
        return await self.client.rpc("get_inventory", "catalog", params={"sku_ids": sku_ids})

    async def get_offers(self, items):
        batches = [items[index:index + 200] for index in range(0, len(items), 200)]
        result = []
        # 有界并发，避免全目录启动时逐条读取或无限并发。
        for offset in range(0, len(batches), 4):
            replies = await asyncio.gather(*[self.client.rpc("offers", "catalog", params={"items": batch}) for batch in batches[offset:offset + 4]])
            for reply in replies:
                if not isinstance(reply.get("items"), list):
                    raise CommerceError("COMMERCE_INVALID_RESPONSE", "交易中心报价列表无效")
                result.extend(reply["items"])
        return result

    async def get_order(self, order_id, *, buyer_id):
        return await self.client.rpc("get_order", buyer_id, params={"order_id": order_id})

    async def list_orders(self, *, buyer_id, status=None, offset=0, limit=20):
        return await self.client.rpc("list_orders", buyer_id, params={"status": status, "offset": offset, "limit": limit})


def build_trade_services(settings, bus):
    client = CommerceClient(settings.commerce_service_url, settings.commerce_buyer_token)
    return RemoteTradeStore(client), RemoteConfirmationService(client, bus=bus)
