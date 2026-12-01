"""统一交易中心客户端：只使用隔离 HTTP，不接触正式交易库。"""
from dataclasses import asdict
from types import SimpleNamespace
import json

import httpx
import pytest

from app.application.usecases.order_usecases import OrderItemInput, PlaceOrderUseCase, QueryOrderUseCase, CancelOrderUseCase
from app.domain.order.address import Address
from app.domain.order.ports.trade_store import TradeStoreError
from app.infrastructure.eventbus import TradeEventBus


def address():
    return Address("测试收件人", "CN", "上海", "上海", "测试地址", "200000", "")


def remote(handler):
    from app.infrastructure.central_commerce import CommerceClient, RemoteConfirmationService, RemoteTradeStore
    client = CommerceClient("https://commerce.test", "isolated-service-token", transport=httpx.MockTransport(handler))
    bus = TradeEventBus()
    return client, RemoteConfirmationService(client, bus=bus), RemoteTradeStore(client), bus


async def test_shared_commerce_prepares_from_ids_without_trusting_local_prices_and_resolves_same_order():
    seen = []
    confirmation = {"confirmation_id": "central-confirmation", "status": "pending", "result": None}
    order = {"order_id": "central-order", "status": "CONFIRMED", "payment_status": "UNVERIFIED", "shipments": []}
    def handler(request):
        assert request.url.path == "/v1/buyer/rpc"
        assert request.headers["authorization"] == "Bearer isolated-service-token"
        body = json.loads(request.content); seen.append(body)
        assert body["buyer_id"] == "buyer-1" and body["session_id"] == "session-1"
        if body["op"] == "prepare_order":
            assert body["params"]["items"] == [{"product_id": "P1", "sku_id": "P1-S1", "quantity": 2}]
            assert body["params"]["shipping_address"] == asdict(address())
            assert body["params"]["request_id"]
            return httpx.Response(200, json={"result": {"confirmation_required": True, "confirmation": confirmation}})
        assert body["op"] == "resolve_confirmation"
        assert body["params"] == {"confirmation_id": "central-confirmation", "snapshot_hash": "hash", "approved": True}
        return httpx.Response(200, json={"result": {"confirmation_required": False, "confirmation": {**confirmation, "status": "approved", "result": order}, "order": order}})
    client, service, store, bus = remote(handler)
    queue = bus.subscribe("session-1")
    prepared = await PlaceOrderUseCase(service).execute("buyer-1", [OrderItemInput("P1", "P1-S1", 2)], address(), session_id="session-1")
    assert prepared["confirmation"]["confirmation_id"] == "central-confirmation"
    assert queue.get_nowait().type == "confirmation.required"
    resolved = await service.resolve("central-confirmation", "buyer-1", "session-1", "hash", True)
    assert resolved["order"]["order_id"] == "central-order"
    assert queue.get_nowait().type == "confirmation.resolved"
    assert len(seen) == 2
    await client.close()


async def test_unknown_prepare_result_reuses_request_key_on_retry():
    ids = []
    def handler(request):
        body = json.loads(request.content); ids.append(body["params"]["request_id"])
        if len(ids) == 1: raise httpx.ReadTimeout("unknown result", request=request)
        return httpx.Response(200, json={"result": {"confirmation_required": True, "confirmation": {"confirmation_id": "C1", "status": "pending"}}})
    client, service, _, _ = remote(handler)
    with pytest.raises(TradeStoreError) as failure:
        await service.prepare_order("buyer-1", "session-1", [OrderItemInput("P1", "P1-S1", 1)], address())
    assert failure.value.code == "COMMERCE_UNAVAILABLE"
    await service.prepare_order("buyer-1", "session-1", [OrderItemInput("P1", "P1-S1", 1)], address())
    assert ids[0] == ids[1]
    await client.close()


async def test_all_confirmation_order_and_agent_tool_reads_delegate_with_owner_identity():
    seen = []
    def handler(request):
        body = json.loads(request.content); seen.append(body)
        op = body["op"]
        values = {
            "get_confirmation": {"confirmation_required": True, "confirmation": {"confirmation_id": "C1"}},
            "list_confirmations": {"confirmations": [{"confirmation_id": "C1"}]},
            "get_order": {"order_id": "O1", "shipments": [{"id": "S1", "tracking_no": "T1"}]},
            "list_orders": {"orders": [{"order_id": "O1"}], "total": 1, "offset": 0, "limit": 20},
            "agent_state": {"orders": [{"order_id": "O1", "payment_status": "UNVERIFIED"}]},
            "prepare_cancel": {"confirmation_required": True, "confirmation": {"confirmation_id": "C2"}},
            "get_inventory": {"P1-S1": 3},
            "offers": {"items": [{"product_id": "P1", "sku_id": "P1-S1", "unit_price_minor": 4200, "currency": "CNY", "stock": 3}]},
        }
        return httpx.Response(200, json={"result": values[op]})
    client, service, store, _ = remote(handler)
    assert (await service.get("C1", "buyer-1", "session-1"))["confirmation"]["confirmation_id"] == "C1"
    assert len((await service.list("buyer-1", "session-1"))["confirmations"]) == 1
    assert (await QueryOrderUseCase(store).execute("O1", buyer_id="buyer-1"))["shipments"][0]["tracking_no"] == "T1"
    assert (await store.list_orders(buyer_id="buyer-1"))["orders"][0]["order_id"] == "O1"
    assert (await service.agent_state("buyer-1", "session-1"))["orders"][0]["order_id"] == "O1"
    assert (await CancelOrderUseCase(service).execute("O1", "调整需求", buyer_id="buyer-1", session_id="session-1"))["confirmation"]["confirmation_id"] == "C2"
    assert await store.get_inventory(["P1-S1"]) == {"P1-S1": 3}
    assert (await store.get_offers([{"product_id": "P1", "sku_id": "P1-S1"}]))[0]["unit_price_minor"] == 4200
    assert [body["op"] for body in seen] == ["get_confirmation", "list_confirmations", "get_order", "list_orders", "agent_state", "prepare_cancel", "get_inventory", "offers"]
    assert all(body["buyer_id"] == "buyer-1" for body in seen[:6])
    await client.close()


@pytest.mark.parametrize("reply,code", [(httpx.Response(403, json={"error": {"code": "OWNER_MISMATCH", "message": "无权读取"}}), "OWNER_MISMATCH"), (httpx.Response(200, json={"unexpected": True}), "COMMERCE_INVALID_RESPONSE"), (httpx.Response(503, text="private server traceback"), "COMMERCE_UNAVAILABLE")])
async def test_remote_errors_fail_closed_and_never_expose_private_transport_content(reply, code):
    client, _, store, _ = remote(lambda request: reply)
    with pytest.raises(TradeStoreError) as failure:
        await store.get_order("O1", buyer_id="buyer-1")
    assert failure.value.code == code
    assert "private server traceback" not in str(failure.value)
    assert "isolated-service-token" not in str(failure.value)
    await client.close()


def test_unconfigured_or_credential_embedded_service_rejected_without_local_fallback():
    from app.infrastructure.central_commerce import CommerceClient
    for url, token in [("", "token"), ("https://commerce.test", ""), ("http://secret:password@commerce.test", "token"), ("file:///tmp/trade.db", "token")]:
        with pytest.raises(ValueError): CommerceClient(url, token)


async def test_remote_inventory_cannot_be_seeded_from_catalog():
    client, _, store, _ = remote(lambda request: pytest.fail("不应发送种子写入"))
    with pytest.raises(TradeStoreError) as failure:
        await store.initialize_inventory([])
    assert failure.value.code == "COMMERCE_SEED_FORBIDDEN"
    await client.close()


async def test_product_repository_uses_central_offer_price_and_stock_and_hides_unavailable_specs():
    from app.infrastructure.persistence.in_memory_repositories import InMemoryProductRepository
    from app.domain.catalog.product import Product
    from app.domain.catalog.sku import Sku
    from app.domain.catalog.money import Money
    repo = InMemoryProductRepository([Product("P1", "标题", "品牌", "旅行装备", "CN", "说明", skus=[
        Sku("P1-S1", "可售规格", Money.of(99900, "USD"), 999),
        Sku("P1-S2", "不可售规格", Money.of(88800, "USD"), 888),
    ])])
    def handler(request):
        body = json.loads(request.content)
        assert body["op"] == "offers"
        return httpx.Response(200, json={"result": {"items": [
            {"product_id": "P1", "sku_id": "P1-S1", "available": True, "item_id": "merchant-item-1", "unit_price_minor": 4200, "currency": "CNY", "stock": 3, "merchant_id": "merchant-main", "revision": 7},
            {"product_id": "P1", "sku_id": "P1-S2", "available": False, "reason": "ITEM_OFF_SHELF"},
        ]}})
    client, _, store, _ = remote(handler)
    repo.bind_offers(store.get_offers)
    product = await repo.find_by_id("P1")
    assert product.skus[0].price == Money.of(4200, "CNY")
    assert product.skus[0].stock == 3
    assert product.skus[0].item_id == "merchant-item-1"
    assert product.skus[0].offer_revision == 7
    assert product.skus[1].stock == 0 and product.skus[1].offer_available is False
    assert product.skus[1].price.amount_in_minor_units == 0
    await client.close()


async def test_central_catalog_refresh_failure_cannot_reuse_demo_inventory():
    from app.infrastructure.persistence.in_memory_repositories import InMemoryProductRepository
    repo = InMemoryProductRepository([])
    async def unavailable(_): raise TradeStoreError("COMMERCE_UNAVAILABLE", "不可用")
    repo.bind_offers(unavailable)
    # 空目录无需请求；非空结果必须刷新成功才可以交给调用方。
    assert await repo.list_all() == []
    from app.domain.catalog.product import Product
    from app.domain.catalog.sku import Sku
    from app.domain.catalog.money import Money
    repo = InMemoryProductRepository([Product("P1", "标题", "", "旅行装备", "CN", "", skus=[Sku("S1", "", Money.of(100, "CNY"), 100)])])
    repo.bind_offers(unavailable)
    with pytest.raises(TradeStoreError): await repo.find_by_id("P1")


async def test_remote_startup_never_seeds_inventory(monkeypatch):
    from unittest.mock import AsyncMock, Mock
    import app.composition as composition
    remote_store = SimpleNamespace(remote=True, ready=AsyncMock(), initialize_inventory=AsyncMock(side_effect=AssertionError("不可播种")), get_offers=AsyncMock())
    repo = SimpleNamespace(bind_offers=Mock(), list_all=AsyncMock(side_effect=AssertionError("不可先读种子")))
    monkeypatch.setattr(composition, "bootstrap_product_index", AsyncMock(return_value=True))
    monkeypatch.setattr(composition, "bootstrap_category_knowledge", AsyncMock())
    container = composition.Container(settings=SimpleNamespace(automation_worker_mode="off"), bus=None, orchestrator=None,
        cache=None, semantic_cache=None, task_queue=None, backplane=None, query_order=None, cancel_order=None,
        product_repo=repo, embedder=None, vector_index=SimpleNamespace(required=False), knowledge_base=None,
        db_engine=None, trade_store=remote_store)
    await container.startup()
    remote_store.ready.assert_awaited_once()
    remote_store.initialize_inventory.assert_not_awaited()
    repo.bind_offers.assert_called_once_with(remote_store.get_offers)


def test_trade_service_factory_requires_central_configuration():
    from app.infrastructure.central_commerce import build_trade_services, RemoteConfirmationService, RemoteTradeStore
    with pytest.raises(ValueError): build_trade_services(SimpleNamespace(commerce_service_url="", commerce_buyer_token=""), None)
    store, service = build_trade_services(SimpleNamespace(commerce_service_url="https://commerce.test", commerce_buyer_token="test-only-token"), None)
    assert isinstance(store, RemoteTradeStore) and isinstance(service, RemoteConfirmationService)


async def test_confirmation_http_forwards_stable_request_id_and_remote_unavailability_is_503():
    from fastapi import FastAPI
    from app.presentation.confirmations import register_confirmation_routes
    seen = []
    def handler(request):
        seen.append(json.loads(request.content))
        raise httpx.ReadTimeout("private failure", request=request)
    central, service, _, _ = remote(handler)
    api = FastAPI(); register_confirmation_routes(api, lambda: service)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as browser:
        payload = {"buyer_id": "buyer-1", "session_id": "session-1", "request_id": "stable-browser-request", "items": [{"product_id": "P1", "sku_id": "P1-S1", "quantity": 1}], "shipping_address": asdict(address())}
        response = await browser.post("/commerce/confirmations/orders", json=payload)
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "COMMERCE_UNAVAILABLE"
    assert seen[0]["params"]["request_id"] == "stable-browser-request"
    await central.close()


async def test_unavailable_central_offer_is_not_rendered_as_free_or_demo_price():
    from app.application.usecases.catalog_search import CatalogSearchUseCase
    from app.domain.catalog.product_search_spec import ProductSearchSpec
    from app.infrastructure.persistence.in_memory_repositories import InMemoryProductRepository
    from app.domain.catalog.product import Product
    from app.domain.catalog.sku import Sku
    from app.domain.catalog.money import Money
    product = Product("P1001", "背包", "", "旅行装备", "CN", "", skus=[Sku("P1001-S1", "", Money.of(0, "CNY"), 0, offer_available=False)])
    result = await CatalogSearchUseCase(InMemoryProductRepository([product])).execute(ProductSearchSpec(product_id="P1001"))
    assert not result["hits"]
    rejected = result["filtered_out"][0]
    assert rejected["reason"] == "offer_unavailable"
    assert "price_major" not in rejected


async def test_real_server_reads_offers_order_and_health_from_one_central_client(monkeypatch, tmp_path):
    from unittest.mock import AsyncMock
    from app.presentation import server
    seen = []
    def handler(request):
        body = json.loads(request.content); seen.append(body)
        if body["op"] == "get_inventory": value = {}
        elif body["op"] == "offers": value = {"items": [{"product_id": "P1", "sku_id": "S1", "available": True, "unit_price_minor": 4200, "currency": "CNY", "stock": 3}]}
        elif body["op"] == "list_orders": value = {"orders": [{"order_id": "CENTRAL-O1"}], "total": 1, "offset": 0, "limit": 20}
        else: value = {"order_id": "CENTRAL-O1", "payment_status": "UNPAID"}
        return httpx.Response(200, json={"result": value})
    central, service, store, bus = remote(handler)
    container = SimpleNamespace(confirmations=service, trade_store=store, bus=bus, backplane=None,
        cancel_order=CancelOrderUseCase(service), query_order=QueryOrderUseCase(store), orchestrator=None,
        startup=AsyncMock(), shutdown=AsyncMock(), db_engine=None, trade_db_engine=None,
        settings=SimpleNamespace(llm_model="isolated-model", data_dir=tmp_path),
        semantic_cache=SimpleNamespace(enabled=False), cache=SimpleNamespace(enabled=False), task_queue=None)
    monkeypatch.setattr(server, "build_container", AsyncMock(return_value=container))
    api = server.build_app()
    async with api.router.lifespan_context(api):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as browser:
            quotes = await browser.post("/commerce/offers?buyer_id=buyer-1", json={"items": [{"product_id": "P1", "sku_id": "S1"}]})
            assert quotes.status_code == 200 and quotes.json()["items"][0]["unit_price_minor"] == 4200
            orders = await browser.get("/commerce/orders?buyer_id=buyer-1")
            assert orders.json()["orders"][0]["order_id"] == "CENTRAL-O1"
            order = await browser.get("/commerce/orders/CENTRAL-O1?buyer_id=buyer-1")
            assert order.json()["payment_status"] == "UNPAID"
            health = await browser.get("/health")
            assert health.status_code == 200 and health.json()["trade_database"] == "commerce-service"
    assert {body["op"] for body in seen} == {"offers", "list_orders", "get_order", "get_inventory"}
    await central.close()


async def test_agent_query_tool_reads_the_same_central_order_and_fails_closed():
    from app.application.tools.order_tools import build_query_order_tool
    from app.infrastructure.context import CommerceContext, CommerceContextSnapshot
    seen = []
    def handler(request):
        body = json.loads(request.content); seen.append(body)
        return httpx.Response(200, json={"result": {"order_id": "CENTRAL-O1", "payment_status": "UNPAID", "fulfillment_status": "UNFULFILLED"}})
    central, _, store, bus = remote(handler)
    token = CommerceContext.set(CommerceContextSnapshot("session-1", "buyer-1", "zh-CN", "CNY"))
    try:
        result = await build_query_order_tool(QueryOrderUseCase(store), bus)(order_id="CENTRAL-O1")
        payload = json.loads(result.content[0].text)
        assert payload["order_id"] == "CENTRAL-O1" and payload["payment_status"] == "UNPAID"
        assert seen[0]["buyer_id"] == "buyer-1" and seen[0]["op"] == "get_order"
    finally:
        CommerceContext.reset(token)
        await central.close()


async def test_committed_remote_confirmation_survives_local_event_delivery_failure():
    from unittest.mock import Mock
    central, service, _, _ = remote(lambda request: httpx.Response(200, json={"result": {"confirmation_required": False, "confirmation": {"confirmation_id": "C1", "status": "approved"}, "order": {"order_id": "CENTRAL-O1"}}}))
    service._bus = SimpleNamespace(publish=Mock(side_effect=RuntimeError("event lost")))
    result = await service.resolve("C1", "buyer-1", "session-1", "hash", True)
    assert result["order"]["order_id"] == "CENTRAL-O1"
    await central.close()


async def test_runtime_container_cannot_fall_back_to_local_trade_store():
    from app.composition import Container
    container = Container(settings=SimpleNamespace(automation_worker_mode="off"), bus=None, orchestrator=None,
        cache=None, semantic_cache=None, task_queue=None, backplane=None, query_order=None, cancel_order=None,
        product_repo=SimpleNamespace(), embedder=None, vector_index=None, knowledge_base=None,
        db_engine=None, trade_store=SimpleNamespace(remote=False))
    with pytest.raises(RuntimeError, match="统一交易"):
        await container.startup()
