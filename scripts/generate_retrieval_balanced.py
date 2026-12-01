"""冻结补充检索诊断集。目的地变化时从原目录重新计算金标，不参考检索排名。"""

from collections import Counter
from pathlib import Path
import json
from scripts import generate_retrieval_v2 as business
from scripts.generate_eval_v1 import _is_available
from scripts.generate_eval_balanced import cheapest_eligible_sku
from scripts.generate_retrieval_multilingual import (
    build_cases as original_language_cases,
)

ROOT = business.ROOT
OUT = ROOT / "eval/retrieval-100"
DESTINATIONS = {"CN": "中国", "JP": "日本", "US": "美国", "SG": "新加坡", "EU": "欧盟"}


def read(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def save(filename, rows):
    if len({r["id"] for r in rows}) != len(rows):
        raise ValueError(f"{filename} ID 重复")
    (OUT / filename).write_text(
        "".join(
            json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows
        ),
        encoding="utf8",
    )


def build_business(records):
    base = read(ROOT / "eval/v2/product_retrieval.jsonl")
    rows = list(base)
    counts = Counter(r["kind"] for r in rows)
    anchors = {r["id"]: r for r in base if r["kind"] == "intent"}
    for country, name in DESTINATIONS.items():
        if country == "CN":
            continue
        for row in business.build_cases(records, ship_to=country):
            if row["kind"] == "empty":
                continue
            row.update(
                id=row["id"] + "-" + country.lower(),
                query=f"收货地改为{name}。{row['query']}",
            )
            if row["kind"] == "intent":
                anchors[row["id"]] = row
            if counts[row["kind"]] < 100:
                rows.append(row)
                counts[row["kind"]] += 1
    # 同一品类/币种/目的地的最低价为负例边界，近邻空结果可重算。
    for currency in ("CNY", "USD", "JPY", "EUR"):
        for country, name in DESTINATIONS.items():
            for original in base[-8:]:
                cap = round(
                    cheapest_eligible_sku(
                        records, original["category"], country, currency
                    )
                    - 0.02,
                    2,
                )
                row = {
                    **original,
                    "id": f"{original['id']}-{country}-{currency}",
                    "ship_to": country,
                    "target_currency": currency,
                    "price_max_major": cap,
                    "query": f"送往{name}的{original['category']}现货，最多花{cap:.2f} {currency}。",
                    "gold_rule": "可售且支持该目的地的候选最低报价仍超预算。",
                }
                if counts["empty"] < 100:
                    rows.append(row)
                    counts["empty"] += 1
    assert counts == {"intent": 100, "specification": 100, "empty": 100}
    return rows, anchors


def build_paraphrases(anchors):
    old = read(ROOT / "eval/v3/semantic_paraphrases.jsonl")
    rows = list(old)
    families = {r["family"]: [] for r in old}
    for row in old:
        families[row["family"]].append(row)
    for country, name in DESTINATIONS.items():
        if country == "CN":
            continue
        for family, triplet in families.items():
            reference = anchors[f"v2-{family:02d}-intent-{country.lower()}"]
            if not reference["relevant_canonical_ids"]:
                continue
            for seed in triplet:
                rows.append(
                    {
                        **seed,
                        "id": seed["id"] + "-" + country.lower(),
                        "pair_id": seed["pair_id"] + "-" + country.lower(),
                        "ship_to": country,
                        "reference_case_id": reference["id"],
                        "relevant_canonical_ids": reference["relevant_canonical_ids"],
                        "query": f"寄往{name}，{seed['query']}",
                        "provenance": "修改收货地，按千件目录重算同款金标。",
                    }
                )
            if len(rows) == 300:
                return rows
    raise ValueError("正例家族不足")


def build_language(records):
    rows = original_language_cases(records)
    original = list(rows)
    for mode in ("monolingual", "cross_language"):
        unique = {r["query"] for r in original if r["mode"] == mode}
        for round_, country in enumerate(
            ("JP", "US", "SG", "EU", "JP", "US", "SG", "EU")
        ):
            for seed in original:
                if seed["mode"] != mode or seed["query_language"] not in ("en", "zh"):
                    continue
                if seed["query_language"] == "zh":
                    query = (
                        f"{seed['query']}，需要寄到{DESTINATIONS[country]}。"
                        if round_ < 4
                        else f"送往{DESTINATIONS[country]}，请查现货：{seed['query']}。"
                    )
                else:
                    place = {
                        "JP": "Japan",
                        "US": "the United States",
                        "SG": "Singapore",
                        "EU": "the EU",
                    }[country]
                    query = (
                        f"{seed['query']}, for delivery to {place}."
                        if round_ < 4
                        else f"What is in stock for shipping to {place}? I'm looking for: {seed['query']}."
                    )
                if query in unique or len(unique) >= 100:
                    continue
                gold = [
                    r
                    for r in records
                    if r["source_platform"] == seed["platform"]
                    and r.get("source_language") == seed["corpus_language"]
                    and r.get("evaluation_family") == seed["family"]
                    and country in r["ships_to"]
                    and _is_available(r)
                ]
                if gold:
                    rows.append(
                        {
                            **seed,
                            "id": seed["id"] + f"-d{round_}",
                            "query": query,
                            "ship_to": country,
                            "relevant_product_ids": [r["product_id"] for r in gold],
                            "relevant_canonical_ids": sorted(
                                {r["canonical_product_id"] for r in gold}
                            ),
                        }
                    )
                    unique.add(query)
        assert len(unique) >= 100
    return rows


def main():
    OUT.mkdir(exist_ok=True)
    rows, anchors = build_business(read(ROOT / "data/catalog-v2.jsonl"))
    save("product_retrieval.jsonl", rows)
    pairs = build_paraphrases(anchors)
    save("semantic_paraphrases.jsonl", pairs)
    save(
        "semantic_references.jsonl",
        [anchors[key] for key in sorted({r["reference_case_id"] for r in pairs})],
    )
    save(
        "multilingual_retrieval.jsonl",
        build_language(read(ROOT / "data/catalog-v3.jsonl")),
    )


if __name__ == "__main__":
    main()
