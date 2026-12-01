"""在隔离目录验证首次初始化和唯一中央订单；不读取本机 .env 或运行库。"""
import json
import os
from pathlib import Path
import sqlite3
import subprocess

import pytest

from scripts.bootstrap_local import TOKEN_NAMES, initialize, load_environment


def test_empty_initialization_keeps_business_empty_and_tokens_private(tmp_path):
    result = initialize(tmp_path)
    env = load_environment(tmp_path)
    assert result["created"] is True and result["catalog_count"] == 0
    assert len({env[name] for name in TOKEN_NAMES}) == 5
    assert all(len(env[name]) >= 40 for name in TOKEN_NAMES)
    assert not any(env[name] in json.dumps(result) for name in TOKEN_NAMES)
    if os.name != "nt":
        assert Path(result["config_path"]).stat().st_mode & 0o777 == 0o600
        assert Path(result["runtime_dir"]).stat().st_mode & 0o777 == 0o700
    with sqlite3.connect(env["COMMERCE_DB_PATH"]) as db:
        assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM merchant_products").fetchone()[0] == 0
    assert env["COMMERCE_MOCK_PAYMENTS_ENABLED"] == "false"
    assert set(env["KNOWLEDGE_ALLOWED_TENANTS"].split(',')) == {"default", "workspace-main"}
    assert not (tmp_path / ".env").exists()


def test_repeated_init_preserves_config_and_business_changes(tmp_path):
    initialize(tmp_path, demo=True)
    env = load_environment(tmp_path)
    from commerce.persistence.database import CoreDatabase
    db = CoreDatabase(env["COMMERCE_DB_PATH"])
    with db.transaction() as repo:
        product = repo.all("products")[0]
        product["stock"] = 3
        repo.save("products", product)
    assert initialize(tmp_path, demo=True)["created"] is False
    assert load_environment(tmp_path) == env
    with db.snapshot() as repo:
        assert repo.get("products", product["id"])["stock"] == 3
    with pytest.raises(RuntimeError, match="另一模式"):
        initialize(tmp_path, demo=False)


def test_existing_unmanaged_runtime_is_not_modified(tmp_path):
    root = tmp_path / "runtime/local"
    root.mkdir(parents=True)
    sentinel = root / "commerce.sqlite3"
    sentinel.write_bytes(b"existing-business-data")
    with pytest.raises(RuntimeError, match="已有目录不会被覆盖"):
        initialize(tmp_path, demo=True)
    assert sentinel.read_bytes() == b"existing-business-data"
    assert list(root.iterdir()) == [sentinel]


def test_initializer_does_not_read_or_modify_project_env(tmp_path, monkeypatch):
    source = tmp_path / ".env"
    source.write_text("COMMERCE_DB_PATH=/existing/business.sqlite3\nLLM_API_KEY=private-example\n", encoding="utf-8")
    monkeypatch.setenv("COMMERCE_DB_PATH", "/existing/business.sqlite3")
    initialize(tmp_path)
    env = load_environment(tmp_path)
    assert env["COMMERCE_DB_PATH"] == str(tmp_path / "runtime/local/commerce.sqlite3")
    assert "LLM_API_KEY" not in env
    assert source.read_text(encoding="utf-8").startswith("COMMERCE_DB_PATH=/existing/business.sqlite3")


def test_custom_runtime_excludes_secrets_and_databases_from_git(tmp_path):
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    runtime = tmp_path / "custom-private-runtime"
    initialize(tmp_path, runtime_dir=runtime)
    assert (runtime / ".gitignore").read_text(encoding="utf-8") == "*\n"
    result = subprocess.run(["git", "check-ignore", "custom-private-runtime/config.json",
                             "custom-private-runtime/commerce.sqlite3", "custom-private-runtime/knowledge.sqlite3"],
                            cwd=tmp_path, capture_output=True, text=True, check=True)
    assert len(result.stdout.splitlines()) == 3


@pytest.mark.asyncio
async def test_empty_catalog_startup_does_not_embed_reference_products(tmp_path, monkeypatch):
    initialize(tmp_path)
    env = load_environment(tmp_path)
    assert Path(env["GLOBEX_CATALOG_PATH"]).name == "catalog-empty.jsonl"
    assert env["COMMERCE_CATALOG_PATH"] == env["GLOBEX_CATALOG_PATH"]
    monkeypatch.setenv("GLOBEX_CATALOG_PATH", env["GLOBEX_CATALOG_PATH"])
    from app.infrastructure.persistence.in_memory_repositories import InMemoryProductRepository
    from app.infrastructure.vector.index_bootstrap import bootstrap_product_index
    class UnexpectedCall:
        def __getattr__(self, name):
            raise AssertionError("空目录不应调用向量服务：" + name)
    repo = InMemoryProductRepository()
    assert await repo.list_all() == []
    assert await bootstrap_product_index(repo, UnexpectedCall(), UnexpectedCall()) is False


def test_failed_initialization_leaves_no_partial_runtime(tmp_path, monkeypatch):
    from scripts import bootstrap_local
    def fail():
        raise RuntimeError("invalid catalog")
    monkeypatch.setattr(bootstrap_local, "_demo_records", fail)
    with pytest.raises(RuntimeError, match="invalid catalog"):
        initialize(tmp_path, demo=True)
    assert not (tmp_path / "runtime/local").exists()
    assert not list((tmp_path / "runtime").iterdir())


def test_symlink_runtime_is_rejected(tmp_path):
    destination = tmp_path / "business"
    destination.mkdir()
    link = tmp_path / "linked"
    try:
        link.symlink_to(destination, target_is_directory=True)
    except OSError:
        pytest.skip("当前平台不允许创建符号链接")
    with pytest.raises(RuntimeError, match="符号链接"):
        initialize(tmp_path, demo=True, runtime_dir=link)
    assert not list(destination.iterdir())


def test_demo_is_explicit_small_catalog_with_central_offers(tmp_path, monkeypatch):
    initialize(tmp_path, demo=True)
    env = load_environment(tmp_path)
    monkeypatch.setenv("GLOBEX_CATALOG_PATH", env["GLOBEX_CATALOG_PATH"])
    from app.infrastructure.persistence.seed_products import build_seed_products
    from commerce.domain.order.buyer import BuyerService
    from commerce.persistence.database import CoreDatabase
    products = build_seed_products()
    assert len(products) == 12
    assert all(p.data_provenance == "synthetic-local-demo" for p in products)
    buyer = BuyerService(CoreDatabase(env["COMMERCE_DB_PATH"]))
    offers = buyer.rpc("offers", "demo-buyer", "", {"items": [
        {"product_id": p.product_id, "sku_id": s.sku_id} for p in products for s in p.skus
    ]})["items"]
    assert all(row["available"] and row["stock"] == 20 for row in offers)
    assert all(row["sales_channels"][0]["platform"] == "Amazon" for row in offers)


def test_missing_explicit_catalog_never_falls_back(tmp_path, monkeypatch):
    monkeypatch.setenv("GLOBEX_CATALOG_PATH", str(tmp_path / "missing.jsonl"))
    from app.infrastructure.persistence.seed_products import build_seed_products
    with pytest.raises(RuntimeError, match="商品目录不存在"):
        build_seed_products()


def test_catalog_falls_back_to_installed_commerce_resource(tmp_path, monkeypatch):
    from app.infrastructure.persistence import seed_products
    from commerce.resources import resource_root
    monkeypatch.delenv("GLOBEX_CATALOG_PATH", raising=False)
    monkeypatch.setattr(seed_products, "_CATALOG_FIXTURE", tmp_path / "missing.jsonl")
    assert seed_products.catalog_fixture_path() == resource_root() / "data/catalog-v3.jsonl"
    assert len(seed_products.build_seed_products()) == 3700


@pytest.mark.asyncio
async def test_demo_order_cancel_payment_refund_share_one_central_ledger(tmp_path):
    import httpx
    from commerce.api import Settings, create_app
    from commerce.domain.order.operations import validate_inventory
    from commerce.persistence.database import CoreDatabase
    from commerce.sdk import AsyncClient

    initialize(tmp_path, demo=True)
    env = load_environment(tmp_path)
    db = CoreDatabase(env["COMMERCE_DB_PATH"])
    settings = Settings(env["COMMERCE_DB_PATH"], env["COMMERCE_BUYER_TOKEN"], env["COMMERCE_MERCHANT_TOKEN"],
                        teaching_mode=True, mock_payments_enabled=True, mock_refunds_enabled=True)
    app = create_app(settings, db=db)
    with db.snapshot() as repo:
        product = repo.all("products")[0]
    async with app.router.lifespan_context(app):
        async with AsyncClient("https://test.invalid", settings.buyer_token, transport=httpx.ASGITransport(app)) as buyer, \
                AsyncClient("https://test.invalid", settings.merchant_token, transport=httpx.ASGITransport(app)) as merchant:
            async def b(op, params):
                return await buyer.buyer_rpc(op, buyer_id="test-buyer", session_id="test-session", params=params)

            async def m(op, params):
                return await merchant.merchant_rpc(op, tenant_id="workspace-main", actor_id="owner", params=params)

            async def resolve(proposal):
                confirm = proposal["confirmation"]
                return await b("resolve_confirmation", {"confirmation_id": confirm["confirmation_id"],
                    "snapshot_hash": confirm["snapshot_hash"], "approved": True})

            async def order(key):
                proposal = await b("prepare_order", {"request_id": key,
                    "items": [{"product_id": product["sourceId"], "sku_id": product["sourceSkuId"], "quantity": 1}],
                    "shipping_address": {"receiver": "测试", "country_code": "CN", "city": "上海", "detail": "测试地址"}})
                created = (await resolve(proposal))["order"]
                assert (await resolve(proposal))["order"] == created
                return created

            first = await order("first")
            assert (await m("repo.all", {"kind": "orders"}))[0]["id"] == first["order_id"]
            with db.snapshot() as repo:
                assert repo.get("products", product["id"])["reserved"] == 1
            cancel = await b("prepare_cancel", {"order_id": first["order_id"], "request_id": "cancel", "reason": "隔离测试"})
            assert (await resolve(cancel))["order"]["status"] == "CANCELLED"
            second = await order("second")
            payment = (await b("prepare_payment", {"order_id": second["order_id"], "request_id": "payment"}))["payment"]
            paid = await b("confirm_payment", {"payment_id": payment["payment_id"], "request_id": "pay"})
            assert paid["order"]["payment_status"] == "PAID"
            eligible = await b("get_aftersale_eligibility", {"order_id": second["order_id"]})
            case = (await b("create_aftersale", {"request_id": "refund", "order_id": second["order_id"],
                "expected_order_revision": eligible["order_revision"], "kind": "CANCEL_REFUND",
                "lines": [{"line_id": eligible["lines"][0]["line_id"], "quantity": 1,
                           "amount_minor": int(round(float(product["salePrice"]) * 100))}], "reason": "隔离测试"}))["case"]
            preview = await m("aftersales.preview", {"case_id": case["case_id"], "expected_revision": case["revision"], "action": "APPROVE"})
            refunded = (await m("aftersales.confirm", {"preview_id": preview["preview_id"], "request_id": "approve-refund"}))["case"]
            assert refunded["status"] == "COMPLETED" and refunded["refund_status"] == "SUCCEEDED"
    with db.snapshot() as repo:
        assert repo.get("products", product["id"])["stock"] == 20
        assert repo.get("products", product["id"])["reserved"] == 0
        assert repo.conn.execute("SELECT count(*) FROM orders").fetchone()[0] == 2
        assert not repo.conn.execute("SELECT 1 FROM sqlite_master WHERE name='business_orders'").fetchone()
        validate_inventory(repo)
