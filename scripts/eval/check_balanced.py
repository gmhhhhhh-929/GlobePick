"""核对各扩展集的量级、可执行输入、金标和历史基准指纹；不发模型请求。"""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from scripts.eval.eval_quality import validate_official_eval_fixture
from scripts.eval.harness.contracts import load_suite
from app.domain.catalog.exchange_rate import ExchangeRateTable

from scripts.generate_retrieval_balanced import read, ROOT, OUT, build_language


def histogram(rows, field):
    return dict(sorted(Counter(r[field] for r in rows).items()))


def check_empty(row, records, rates):
    materials = set(row.get("required_material_tags", []))
    for product in records:
        if (
            row["category"] != product["category"]
            or row["ship_to"] not in product["ships_to"]
            or not materials.issubset(product["material_tags"])
        ):
            continue
        for sku in product["skus"]:
            price = (
                sku["price_major"]
                * rates[sku["currency"]]
                / rates[row["target_currency"]]
            )
            if sku["stock"] > 0 and price <= row["price_max_major"]:
                raise ValueError(
                    f"{row['id']} 的无结果金标遗漏可售规格 {sku['sku_id']}"
                )


def check():
    commerce = ROOT / "eval/commerce-100"
    errors, business = validate_official_eval_fixture(commerce, cases_per_class=100)
    if errors:
        raise ValueError(errors)
    for catalog, data in (("v1", commerce), ("v2", OUT)):
        records = read(ROOT / f"data/catalog-{catalog}.jsonl")
        for row in read(data / "product_retrieval.jsonl"):
            if row["kind"] == "empty":
                check_empty(row, records, ExchangeRateTable().rates_to_cny)
    suite = load_suite(ROOT / "eval/harness/balanced-100/suite.json")
    variants = defaultdict(set)
    splits = defaultdict(set)
    for row in suite["_cases"]:
        key = row["case_family"]
        inputs = (
            row.get("fixture")
            or row.get("inputs")
            or row.get("budgets")
            or row.get("skill_title")
        )
        fingerprint = json.dumps(inputs, sort_keys=True, ensure_ascii=False)
        if fingerprint in variants[key]:
            raise ValueError(f"{key} 存在相同参数")
        variants[key].add(fingerprint)
        splits[key].add(row["split"])
    assert len(variants) == 54 and all(len(v) == 100 for v in variants.values())
    assert all(len(v) == 1 for v in splits.values())
    secondary = read(OUT / "product_retrieval.jsonl")
    assert histogram(secondary, "kind") == {
        "intent": 100,
        "specification": 100,
        "empty": 100,
    }
    groups = defaultdict(set)
    for row in secondary:
        groups[row["family"]].add(row["split"])
    assert all(len(v) == 1 for v in groups.values())
    language = read(OUT / "multilingual_retrieval.jsonl")
    records = read(ROOT / "data/catalog-v3.jsonl")
    if language != build_language(records):
        raise ValueError("多语言金标与平台、语种、目的地、库存不一致")
    from scripts.eval.full_catalog_retrieval import build_cases

    queries = build_cases(records, balanced=True)
    assert len({q["id"] for q in queries}) == len(queries)
    semantic = read(OUT / "semantic_paraphrases.jsonl")
    assert histogram(semantic, "query_kind") == {
        "direct": 100,
        "synonym": 100,
        "scenario": 100,
    }
    skill = histogram(
        json.loads((ROOT / "eval/learning/skill-cases-v2.json").read_text())["cases"],
        "group",
    )
    extensions = histogram(
        json.loads((ROOT / "eval/extensions/v1/suite.json").read_text())["cases"],
        "group",
    )
    assert set(skill.values()) == set(extensions.values()) == {100}
    history = [
        ROOT / "eval/v1/agent_cases.yaml",
        ROOT / "eval/v1/product_retrieval.jsonl",
        ROOT / "eval/v1/knowledge_retrieval.jsonl",
        ROOT / "eval/v2/product_retrieval.jsonl",
        ROOT / "eval/v3/semantic_paraphrases.jsonl",
        ROOT / "eval/v3/multilingual_retrieval.jsonl",
        ROOT / "eval/harness/v1/cases.json",
        ROOT / "eval/harness/v1/cache-layout-cases.json",
        ROOT / "eval/harness/v1/skill-catalog-cases.json",
    ]
    return dict(
        commerce=business,
        harness=histogram(suite["_cases"], "layer"),
        harness_families=len(variants),
        harness_split=histogram(suite["_cases"], "split"),
        supplementary=histogram(secondary, "kind"),
        paraphrases=histogram(semantic, "query_kind"),
        multilingual=histogram(language, "mode"),
        unique_queries_per_mode={
            mode: len({r["query"] for r in language if r["mode"] == mode})
            for mode in histogram(language, "mode")
        },
        skill=skill,
        extensions=extensions,
        historical_fixtures_sha256={
            str(p.relative_to(ROOT)): sha256(p.read_bytes()).hexdigest()
            for p in history
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = json.dumps(check(), ensure_ascii=False, indent=2)
    print(report)
    if args.output:
        args.output.write_text(report + "\n")
