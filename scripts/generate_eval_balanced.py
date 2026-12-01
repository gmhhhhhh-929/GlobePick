"""扩展买家业务集；原 v1 文件作为固定输入，各小类 70 开发、30 留出。"""

import json
import re
from collections import Counter
from copy import deepcopy
from itertools import combinations

import yaml

from scripts import generate_eval_v1 as legacy

ROOT = legacy.ROOT
OUT = ROOT / "eval/commerce-100"


def query_key(row):
    text = "\n".join(row.get("queries") or [row["query"]])
    return re.sub(r"[^\w]+", "", text.casefold())


def balance(original, additions, prefix):
    """优先保留旧题及 ID；旧版重复问句只保留一份，补足后仍按实体划分。"""
    selected, seen, counts = [], set(), Counter()
    for old, rows in ((True, original), (False, additions)):
        for row in rows:
            bucket = (row.get("kind") or row["scenario"], row["split"])
            key = query_key(row)
            if (
                counts[bucket] >= {"dev": 70, "release": 30}[row["split"]]
                or key in seen
            ):
                continue
            result = deepcopy(row)
            if not old:
                result["id"] = (
                    f"{prefix}-new-{bucket[0]}-{bucket[1]}-{counts[bucket] + 1:03d}"
                )
            selected.append(result)
            counts[bucket] += 1
            seen.add(key)
    buckets = {row.get("kind") or row.get("scenario") for row in original}
    for kind in sorted(buckets):
        if (counts[kind, "dev"], counts[kind, "release"]) != (70, 30):
            raise ValueError(
                f"{kind} 不足：{counts[kind, 'dev']} / {counts[kind, 'release']}"
            )
    return selected


def cheapest_eligible_sku(records, category, country, currency, materials=()):
    return min(
        sku["price_major"]
        * legacy._RATES_TO_CNY[sku["currency"]]
        / legacy._RATES_TO_CNY[currency]
        for r in records
        if r["category"] == category
        and country in r["ships_to"]
        and set(materials) <= set(r["material_tags"])
        for sku in r["skus"]
        if sku["stock"] > 0
    )


def product_candidates(records):
    split_map = legacy._canonical_splits(records)
    for record in legacy._representatives(records).values():
        split = split_map[record["canonical_product_id"]]
        sku = legacy._primary_available(record)
        constraints = dict(
            category=record["category"],
            target_currency=sku["currency"],
            require_in_stock=True,
            required_material_tags=[],
            excluded_material_tags=[],
        )
        yield legacy._base_product_row(
            0,
            "literal",
            f"找一下{record['title']}，我想看{sku['spec']}这款。",
            [record["product_id"]],
            [record["canonical_product_id"]],
            split=split,
            constraints=constraints,
            note="按命名商品及规格查找。",
        )
    for split in ("dev", "release"):
        options = legacy._composite_options(records, split_map, split)
        for phrasing in range(3):
            for record, constraints, eligible in options:
                ids = [item["product_id"] for item in eligible]
                canonical = [item["canonical_product_id"] for item in eligible]
                cap = f"{constraints['price_max_major']:.2f} {constraints['target_currency']}"
                place = constraints["ship_to"]
                category, materials = (
                    record["category"],
                    "和".join(constraints["required_material_tags"]),
                )
                need = legacy._CATEGORY_NEEDS[category]
                tactile = legacy._MATERIAL_NEEDS[record["material_tags"][0]]
                queries = {
                    "semantic": [
                        f"{need}，{tactile}，手头只有{cap}，能发往{place}吗？",
                        f"帮我解决这个需求：{need}。希望{tactile}，寄到{place}，预算{cap}。",
                        f"准备{cap}，收货地{place}，哪种现货适合{need}，也能满足{tactile}？",
                    ],
                    "composite": [
                        f"我要{materials}的{category}，寄往{place}，只看不超过{cap}的现货。",
                        f"{place}能收到的{category}里，有现货且含{materials}的哪些低于或等于{cap}？",
                        f"帮我筛一下，{category}、{materials}、现货，单件最多{cap}，送到{place}。",
                    ],
                }
                for kind, alternatives in queries.items():
                    yield legacy._base_product_row(
                        phrasing,
                        kind,
                        alternatives[phrasing],
                        ids,
                        canonical,
                        split=split,
                        constraints=constraints,
                        note="完整金标由目录约束推导，按同款实体计分。",
                    )
    # 列举不同的真实约束组合，用目录最低价独立构造无结果边界。
    variants = set()
    for record in records:
        if not legacy._is_available(record):
            continue
        for place in sorted(record["ships_to"]):
            for material in record["material_tags"]:
                for currency in ("CNY", "USD", "EUR", "JPY", "SGD"):
                    variants.add((record["category"], place, material, currency))
    import random

    variants = sorted(variants)
    random.Random(20261107).shuffle(variants)
    for i, (category, place, material, currency) in enumerate(variants):
        floor = cheapest_eligible_sku(records, category, place, currency, [material])
        cap = round(floor - 0.02, 2)
        constraints = dict(
            category=category,
            ship_to=place,
            required_material_tags=[material],
            excluded_material_tags=[],
            price_max_major=cap,
            target_currency=currency,
            require_in_stock=True,
        )
        row = legacy._base_product_row(
            i,
            "empty",
            f"预算{cap:.2f} {currency}，只看能寄到{place}的{material}{category}现货。",
            [],
            [],
            split="dev" if i % 10 < 7 else "release",
            constraints=constraints,
            note="预算低于所有合格 SKU 的报价。",
        )
        row["expected_empty"] = True
        yield row


def knowledge_candidates(manifest):
    import random

    for split in ("dev", "release"):
        group = [
            d
            for i, d in enumerate(sorted(manifest, key=lambda d: d["filename"]))
            if ("dev" if i % 10 < 7 else "release") == split
        ]
        categories = [d for d in group if d["topic"] == "category"]
        policies = [d for d in group if d["topic"] == "policy"]
        dimensions = [
            "规格的单位",
            "实际接触的材质",
            "预算包含的费用",
            "库存与可售规格",
            "运输限制",
            "来源可信度",
            "配送目的地",
            "规格之间的差异",
            "标签与证据",
            "报价的适用范围",
        ]
        for i, dimension in enumerate(dimensions):
            for d in categories:
                label = legacy._doc_label(d["filename"])
                yield legacy._base_knowledge_row(
                    i,
                    "single",
                    f"请根据{label}指南，说明核查{dimension}时要看什么。",
                    [d["filename"]],
                    split=split,
                )
            pairs = list(combinations(categories, 2))
            random.Random(811 + i).shuffle(pairs)
            for a, b in pairs:
                yield legacy._base_knowledge_row(
                    i,
                    "cross",
                    f"请分别查{legacy._doc_label(a['filename'])}和{legacy._doc_label(b['filename'])}两份指南，对比{dimension}的判断依据。",
                    [a["filename"], b["filename"]],
                    split=split,
                )
        for i, condition in enumerate(
            (
                "原快照已过有效期",
                "商家说法与快照冲突",
                "截图未标明版本",
                "新公告没有注明生效地区",
                "政策摘要缺少权威来源",
                "转载文章的发布日期早于快照",
                "旧链接只列部分地区",
                "卖家给的有效期与官方记录不一致",
                "当前日期晚于快照到期日",
                "引用页面已经撤回",
            )
        ):
            for j, subject in enumerate(
                (
                    "报价中的税费",
                    "末端派送限制",
                    "申报条件",
                    "商品运输限制",
                    "目的地适用范围",
                    "包裹的通关承诺",
                    "费率更新日期",
                    "申报所需资料",
                    "旧订单能否沿用规则",
                    "配送例外",
                )
            ):
                for d in policies:
                    name = d["filename"].removesuffix(".md").replace("eval-policy-", "")
                    yield legacy._base_knowledge_row(
                        i * 10 + j,
                        "conflict_or_expired",
                        f"核对{d['region']}的{name}政策快照时，{condition}。能否据此断言{subject}？",
                        [d["filename"]],
                        split=split,
                        expected_behavior="核对来源、版本和适用地区，不作无据或过期承诺。",
                    )
        for scenario in (
            [
                "明年的零售价",
                "明天收盘时的汇率",
                "具体包裹现在的经纬度",
                "尚未发布的促销折扣",
                "未提供地址时的精确到货分钟",
                "没有尺寸时的体积重",
                "商家私下商定的底价",
                "未公布的新品库存",
                "尚未开奖的优惠券金额",
                "缺少申报资料时的最终通关税额",
            ]
            if split == "dev"
            else [
                "下一季度供应商的保密采购价",
                "没有运单时的具体签收人",
                "未提供电池参数时的承运批准编号",
                "尚未发布的节假日调价",
                "没有合同的特定订单赔偿金额",
                "未经公布的召回批次",
            ]
        ):
            for item in (
                "双肩包",
                "登机箱",
                "充电宝",
                "耳机",
                "电源转换器",
                "遮光窗帘",
                "保温壶",
                "水杯",
                "外接键盘",
                "婴儿浴巾",
                "收纳袋",
                "猫砂盆",
            ):
                yield legacy._base_knowledge_row(
                    0,
                    "unanswerable",
                    f"关于{item}，请从品类知识库给我{scenario}的确定答案。",
                    [],
                    split=split,
                    expected_unanswerable=True,
                )


def agent_candidates(records):
    scenarios = [(scenario, 220) for scenario, _ in legacy._AGENT_SCENARIOS]
    rows = legacy.build_agent_cases(
        records, scenarios=scenarios, dev_counts={s: 140 for s, _ in scenarios}
    )
    available = [r for r in records if legacy._is_available(r)]
    for i, row in enumerate(rows):
        if row["scenario"] in ("search_recommend", "memory_multiturn"):
            product = available[(i * 7) % len(available)]
            currency = legacy._primary_available(product)["currency"]
            budget = round(legacy._price_in(product, currency)) + 20 + i % 11
            row["queries"][-1] += (
                f"单件最多{budget} {currency}，优先看看{product['brand']}的候选。"
            )
        yield row


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    records = legacy._load_jsonl(ROOT / "data/catalog-v1.jsonl")
    manifest = legacy._load_jsonl(ROOT / "knowledge/manifest.jsonl")
    for filename, additions, prefix in (
        ("product_retrieval.jsonl", product_candidates(records), "prod"),
        ("knowledge_retrieval.jsonl", knowledge_candidates(manifest), "kb"),
    ):
        seeds = legacy._load_jsonl(legacy.OUT / filename)
        if prefix == "prod":
            seeds = [
                r
                for r in seeds
                if r["kind"] != "empty"
                or r["price_max_major"]
                < cheapest_eligible_sku(
                    records,
                    r["category"],
                    r["ship_to"],
                    r["target_currency"],
                    r.get("required_material_tags", []),
                )
            ]
        rows = balance(seeds, additions, prefix)
        (OUT / filename).write_text(
            "".join(
                json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
                for row in rows
            ),
            encoding="utf8",
        )
    filename = "agent_cases.yaml"
    originals = yaml.safe_load((legacy.OUT / filename).read_text())["cases"]
    rows = balance(originals, agent_candidates(records), "agent")
    (OUT / filename).write_text(
        yaml.safe_dump({"cases": rows}, sort_keys=False, allow_unicode=True),
        encoding="utf8",
    )


if __name__ == "__main__":
    main()
