"""冻结 54 个 Harness 小类各 100 组参数；沿用原模板归属，开发与留出不混用。"""

import gzip
import json
from collections import Counter
from copy import deepcopy
from pathlib import Path

from scripts.eval.context_cases_v2 import build

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "eval/harness/v1"
OUT = ROOT / "eval/harness/balanced-100"
PRODUCTS = (
    "通勤背包",
    "无线耳机",
    "便携水杯",
    "收纳箱",
    "护眼台灯",
    "充电宝",
    "键盘",
    "鼠标",
    "雨伞",
    "午餐盒",
)
FOCUS = ("预算", "材质", "库存", "运费", "重量", "尺寸", "容量", "颜色", "保修", "交期")


def variant(original, index, contexts):
    row = deepcopy(original)
    layer = row["layer"]
    row["id"] = f"{original['id']}-v{index:02d}"
    if layer == "context":
        current = contexts[row["template_id"]]
        for key in ("fixture", "question", "contains", "association_rules", "rounds"):
            if key in current:
                row[key] = current[key]
        if original.get("expected_black_skus"):
            row["question"] = original["question"]
            row["expected_black_skus"] = [
                {k: sku[k] for k in ("sku_id", "price_major", "currency")}
                for product in row["fixture"]["catalog"]
                for sku in product["skus"]
                if "黑" in sku["spec"]
            ]
            row["contains"] = [sku["sku_id"] for sku in row["expected_black_skus"]]
    elif layer == "agent":
        row["inputs"] = dict(
            unit_price=95 + index,
            stock=6 + index % 31,
            budget=160 + index,
            initial_budget=290 + 2 * index,
            quantity=1 + index % 4,
            address_line=f"评测街{index + 1}号",
            product=PRODUCTS[index % 10],
        )
    elif layer == "cache_replay":
        row["budgets"] = [270 + index, 135 + index, 210 + 2 * index, 135 + index]
    elif layer == "skill_replay":
        row["skill_title"] = PRODUCTS[index // 10] + FOCUS[index % 10] + "核对"
    return row


def main():
    suite = json.loads((BASE / "suite.json").read_text())
    originals = json.loads((BASE / "skill-catalog-cases.json").read_text())
    rows = []
    for index in range(100):
        contexts = (
            {}
            if index == 0
            else {
                row["template_id"]: row
                for row in build(
                    seed=26110700 + index,
                    prefix=f"b{index}",
                    id_base=100000 + index * 500,
                )
            }
        )
        for original in originals:
            row = (
                deepcopy(original) if index == 0 else variant(original, index, contexts)
            )
            row["case_family"] = original["id"]
            rows.append(row)
    counts = Counter(row["case_family"] for row in rows)
    assert len(counts) == 54 and set(counts.values()) == {100}
    # 不把整组 5400 道题塞进默认回归。显式 --suite 才运行扩展集。
    suite.update(
        dataset_version="balanced-100-20261107",
        cases_file="cases.json.gz",
        dataset_provenance="54 个冻结测试家族，各 1 个原用例及 99 个参数变体。保持原家族 dev/holdout 归属。",
    )
    for profile, split in (("dev", "dev"), ("release", "holdout")):
        suite["profiles"][profile]["cases"] = [
            r["id"] for r in rows if r["split"] == split
        ]
    # 重放专项支持的策略显式列在扩展套件中。
    for name in ("cache-layout-suite.json", "skill-catalog-suite.json"):
        for key, value in json.loads((BASE / name).read_text())["strategies"].items():
            suite["strategies"].setdefault(key, value)
    OUT.mkdir(parents=True, exist_ok=True)
    blob = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()
    (OUT / "cases.json.gz").write_bytes(gzip.compress(blob, compresslevel=9, mtime=0))
    (OUT / "suite.json").write_text(
        json.dumps(suite, ensure_ascii=False, indent=2) + "\n"
    )
    print(
        "Harness",
        len(rows),
        Counter(r["layer"] for r in rows),
        Counter(r["split"] for r in rows),
    )


if __name__ == "__main__":
    main()
