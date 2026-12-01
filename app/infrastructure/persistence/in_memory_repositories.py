# -*- coding: utf-8 -*-
"""InMemoryProductRepository / InMemoryOrderRepository

开发态内存仓储实现。ProductRepository 由种子数据初始化；
OrderRepository 提供自增单号（GBX-XXXX 前缀，便于日志排查）。
"""
from __future__ import annotations

import itertools
from typing import Awaitable, Callable, Optional

from app.domain.catalog.ports.product_repository import ProductRepository
from app.domain.catalog.product import Product
from app.domain.catalog.money import Money
from app.domain.order.ports.trade_store import TradeStoreError
from app.domain.order.order import Order
from app.domain.order.ports.order_repository import OrderRepository
from app.infrastructure.persistence.seed_products import build_seed_products


class InMemoryProductRepository(ProductRepository):
    def __init__(self, products: Optional[list[Product]] = None) -> None:
        seed = products if products is not None else build_seed_products()
        self._products: dict[str, Product] = {p.product_id: p for p in seed}
        self._inventory_reader: Callable[[list[str]], Awaitable[dict[str, int]]] | None = None
        self._offer_reader = None

    def bind_inventory(self, reader: Callable[[list[str]], Awaitable[dict[str, int]]]) -> None:
        self._inventory_reader = reader

    def bind_offers(self, reader) -> None:
        self._offer_reader = reader
        self._inventory_reader = None

    async def _refresh_inventory(self, products: list[Product]) -> list[Product]:
        if self._offer_reader is not None and products:
            replies = await self._offer_reader([{"product_id": p.product_id, "sku_id": sku.sku_id} for p in products for sku in p.skus])
            offers = {}
            for row in replies:
                if not isinstance(row, dict): raise TradeStoreError("COMMERCE_INVALID_RESPONSE", "中央报价格式无效")
                key = (row.get("product_id"), row.get("sku_id"))
                if key in offers: raise TradeStoreError("COMMERCE_INVALID_RESPONSE", "中央报价包含重复来源绑定")
                offers[key] = row
            updates = []
            for product in products:
                for sku in product.skus:
                    offer = offers.get((product.product_id, sku.sku_id), {})
                    available = offer.get("available") is True
                    if available:
                        price = Money.of(offer.get("unit_price_minor"), offer.get("currency"))
                        stock = offer.get("stock")
                        if type(stock) is not int or stock < 0:
                            raise TradeStoreError("COMMERCE_INVALID_RESPONSE", "中央库存格式无效")
                    else:
                        price, stock = Money.of(0, "CNY"), 0
                    updates.append((sku, offer, available, price, stock))
            # 整批校验成功才更新；失败时异常传给调用方，绝不使用目录价格库存。
            for sku, offer, available, price, stock in updates:
                sku.price, sku.stock, sku.offer_available = price, stock, available
                sku.item_id = offer.get("item_id", "") if available else ""
                sku.offer_revision = offer.get("revision") if available else None
        if self._inventory_reader is not None:
            stocks = await self._inventory_reader([sku.sku_id for p in products for sku in p.skus])
            for product in products:
                for sku in product.skus:
                    sku.stock = stocks.get(sku.sku_id, 0)
        return products

    async def find_by_id(self, product_id: str) -> Optional[Product]:
        products = await self._refresh_inventory([self._products[product_id]] if product_id in self._products else [])
        return products[0] if products else None

    async def find_by_ids(self, product_ids: list[str]) -> list[Product]:
        return await self._refresh_inventory([self._products[pid] for pid in product_ids if pid in self._products])

    async def list_all(self) -> list[Product]:
        return await self._refresh_inventory(list(self._products.values()))


class InMemoryOrderRepository(OrderRepository):
    def __init__(self) -> None:
        self._orders: dict[str, Order] = {}
        self._counter = itertools.count(1)

    async def save(self, order: Order) -> None:
        self._orders[order.order_id] = order

    async def find_by_id(self, order_id: str) -> Optional[Order]:
        return self._orders.get(order_id)

    async def next_order_id(self) -> str:
        return f"GBX-{next(self._counter):06d}"
