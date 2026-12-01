"""初始化独立开发环境；只有显式 --demo 才创建合成商品和模拟支付配置。"""
from __future__ import annotations

import argparse
from decimal import Decimal
import json
import os
from pathlib import Path
import secrets
import shutil
import sys
import tempfile


SCHEMA = "globex.local-runtime/1"
TOKEN_NAMES = (
    "COMMERCE_BUYER_TOKEN", "COMMERCE_MERCHANT_TOKEN",
    "KNOWLEDGE_BUYER_TOKEN", "KNOWLEDGE_SELLER_TOKEN", "KNOWLEDGE_ADMIN_TOKEN",
)


def _runtime(project: Path, runtime_dir: Path | None) -> Path:
    path = (runtime_dir or project / "runtime/local").expanduser().absolute()
    if path.is_symlink() or path.parent.is_symlink():
        raise RuntimeError("本地运行目录不能是符号链接，请选择新的独立目录。")
    return path.resolve()


def _read_config(path: Path) -> dict:
    if path.is_symlink():
        raise RuntimeError("本地配置不能是符号链接。")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise RuntimeError("本地配置不存在或损坏，请先运行 python scripts/dev.py init；已有目录不会被覆盖。") from None
    if (not isinstance(value, dict) or value.get("schema") != SCHEMA
            or value.get("mode") not in {"demo", "empty"}
            or type(value.get("catalog_count")) is not int
            or not isinstance(value.get("environment"), dict)
            or any(not isinstance(k, str) or not isinstance(v, str) for k, v in value["environment"].items())):
        raise RuntimeError("本地配置格式无效；请保留原文件排查，不要覆盖已有业务数据。")
    env = value["environment"]
    if any(not env.get(key) for key in TOKEN_NAMES) or len({env[key] for key in TOKEN_NAMES}) != len(TOKEN_NAMES):
        raise RuntimeError("本地服务身份配置无效，需要五个不同的非空令牌。")
    return value


def load_environment(project: Path, *, runtime_dir: Path | None = None) -> dict[str, str]:
    """仅供启动器内部使用；返回值含服务令牌，不可输出到日志。"""
    return dict(_read_config(_runtime(project, runtime_dir) / "config.json")["environment"])


def _demo_records() -> list[dict]:
    from commerce.resources import resource_root
    catalog = resource_root() / "data/catalog-v3.jsonl"
    records = []
    for line in catalog.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        # 只选择已支持的真实渠道标签；店铺明确为本地演示，未连接真实平台。
        if row.get("source_platform") != "amazon":
            continue
        row["data_provenance"] = "synthetic-local-demo"
        for index, sku in enumerate(row["skus"]):
            sku.update(currency="CNY", price_major=float(Decimal("39.90") + len(records) * 10 + index), stock=20)
        records.append(row)
        if len(records) == 12:
            break
    if len(records) != 12:
        raise RuntimeError("包内合成商品目录不完整，未初始化演示环境。")
    return records


def _seed_demo(db, records: list[dict]) -> None:
    # 调用方保证是刚创建的独立库；不在已有业务库中补种或覆盖。
    with db.transaction("workspace-main", "local-bootstrap") as repo:
        repo.save("shops", {
            "id": "demo-amazon", "name": "Amazon 本地演示店铺", "platform": "Amazon",
            "site": "US", "externalId": "local-demo-amazon", "authorization": "本地已连接",
            "dataSource": "LOCAL_TEACHING", "sourceProvenance": "SYNTHETIC", "currency": "CNY",
        })
        for row in records:
            for sku in row["skus"]:
                repo.save("products", {
                    "id": "demo-" + sku["sku_id"], "name": row["title"], "sku": sku["sku_id"],
                    "sourceId": row["product_id"], "sourceSkuId": sku["sku_id"], "spec": sku["spec"],
                    "salePrice": str(sku["price_major"]), "saleCurrency": sku["currency"],
                    "stock": 20, "reserved": 0, "quarantined": 0, "salesShopIds": ["demo-amazon"],
                    "dataSource": "LOCAL_TEACHING", "sourceProvenance": "SYNTHETIC",
                    "sourceNotice": "本地演示合成商品、售价与库存，不对应真实平台商品或经营记录。",
                })


def initialize(project: Path, *, demo: bool = False, runtime_dir: Path | None = None) -> dict:
    """首次创建目录，重复调用只检查；绝不覆盖数据库、令牌或升级演示模式。"""
    root = _runtime(project, runtime_dir)
    mode = "demo" if demo else "empty"
    if root.exists():
        config = _read_config(root / "config.json")
        if config["mode"] != mode:
            raise RuntimeError("此目录已初始化为另一模式；请显式选择新的 --runtime-dir，不会改动原数据库。")
        return {"runtime_dir": str(root), "config_path": str(root / "config.json"),
                "demo": demo, "catalog_count": config["catalog_count"], "created": False}

    from commerce.persistence.database import CoreDatabase
    from knowledge.service import KnowledgeService

    root.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".globex-init-", dir=root.parent))
    try:
        # 自定义目录也不把令牌和交易库加入版本库，目录本身不依赖仓库级忽略规则。
        (staging / ".gitignore").write_text("*\n", encoding="utf-8")
        # config 使用最终路径；先在同文件系统临时目录完整初始化，再原子交付。
        env = {key: secrets.token_urlsafe(32) for key in TOKEN_NAMES}
        env.update({
            "DATA_DIR": str(root / "globex"),
            "COMMERCE_DB_PATH": str(root / "commerce.sqlite3"),
            "KNOWLEDGE_DB_PATH": str(root / "knowledge.sqlite3"),
            "COMMERCE_SERVICE_URL": "http://127.0.0.1:8003", "KNOWLEDGE_SERVICE_URL": "http://127.0.0.1:8004",
            "CATEGORY_KNOWLEDGE_MODE": "shared", "KNOWLEDGE_ALLOWED_TENANTS": "default,workspace-main",
            "COMMERCE_TEACHING_MODE": "true" if demo else "false",
            "COMMERCE_MOCK_PAYMENTS_ENABLED": "true" if demo else "false",
            "COMMERCE_MOCK_REFUNDS_ENABLED": "true" if demo else "false",
        })
        (staging / "globex").mkdir()
        db = CoreDatabase(staging / "commerce.sqlite3")
        knowledge = KnowledgeService(staging / "knowledge.sqlite3")
        knowledge.close()
        records = _demo_records() if demo else []
        catalog = staging / ("catalog-demo.jsonl" if demo else "catalog-empty.jsonl")
        catalog.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records), encoding="utf-8")
        env["GLOBEX_CATALOG_PATH"] = str(root / catalog.name)
        env["COMMERCE_CATALOG_PATH"] = str(root / catalog.name)
        if demo:
            _seed_demo(db, records)
        config = {"schema": SCHEMA, "mode": mode, "catalog_count": len(records), "environment": env}
        config_path = staging / "config.json"
        descriptor = os.open(config_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump(config, file, ensure_ascii=False, indent=2)
            file.write("\n")
        # Windows 和 POSIX 均不覆盖已有的非空目录；并发初始化的后来者失败。
        if root.exists() or root.is_symlink():
            raise RuntimeError("目标运行目录已被创建，未覆盖；请检查后重新运行。")
        staging.rename(root)
        return {"runtime_dir": str(root), "config_path": str(root / "config.json"),
                "demo": demo, "catalog_count": len(records), "created": True}
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init",))
    parser.add_argument("--demo", action="store_true", help="在新目录创建 12 个合成商品并启用模拟支付退款")
    parser.add_argument("--runtime-dir", type=Path)
    args = parser.parse_args(argv)
    try:
        result = initialize(Path(__file__).resolve().parents[1], demo=args.demo, runtime_dir=args.runtime_dir)
    except (RuntimeError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
