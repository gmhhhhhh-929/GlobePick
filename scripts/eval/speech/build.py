"""生成电商听写参考文本。每个家族只属于一种切分，所有参考词均来自实际句子。"""

from pathlib import Path
import json
import string

ROOT = Path(__file__).resolve().parents[3]
PRODUCTS = [
    "通勤背包",
    "蓝牙耳机",
    "保温杯",
    "折叠雨伞",
    "旅行收纳包",
    "无线鼠标",
    "护眼台灯",
    "瑜伽垫",
    "充电宝",
    "午餐盒",
]
FEATURES = [
    "轻便耐用",
    "方便清洗",
    "容易收纳",
    "适合送礼",
    "有保修",
    "包装简单",
    "有现货",
    "容易携带",
    "适合出差",
    "说明清楚",
]
PLACES = [
    "上海",
    "北京",
    "杭州",
    "广州",
    "深圳",
    "南京",
    "成都",
    "苏州",
    "厦门",
    "武汉",
]
BRANDS = [
    "Sony",
    "Apple",
    "Nike",
    "Canon",
    "Bose",
    "JBL",
    "Dyson",
    "GoPro",
    "Anker",
    "Logitech",
]
BRAND_ITEMS = [
    "降噪耳机",
    "平板电脑",
    "跑步鞋",
    "相机",
    "无线耳机",
    "蓝牙音箱",
    "吸尘器",
    "运动相机",
    "充电器",
    "鼠标",
]
BUDGETS = [
    "八十",
    "一百二十",
    "一百五十",
    "两百",
    "两百五十",
    "三百",
    "四百",
    "五百",
    "六百",
    "八百",
]
NUMBERS = ["一", "两", "三", "四", "五", "六", "七", "八", "九", "十"]
COLORS = [
    "白色",
    "黑色",
    "红色",
    "蓝色",
    "灰色",
    "绿色",
    "棕色",
    "银色",
    "紫色",
    "橙色",
]

# 不同句型代表不同的用户任务，十种商品和参数用于覆盖同类任务的变体。
TEMPLATES = {
    "shopping": [
        "想买{item}，平时通勤用，要{feature}。",
        "送给朋友一件{item}，优先挑{feature}的。",
        "比较两款{item}，说说哪款更{feature}。",
        "我下周出差，到{place}前能收到{item}吗？",
        "家里已经有一件{item}，想再选个{feature}的。",
        "有没有{feature}的{item}，先给我看三款？",
        "{item}寄到{place}，算上运费要多少钱？",
        "我拿不定主意，{item}应该先看哪些参数？",
        "查一下{color}的{item}还有没有现货。",
        "想找适合日常用的{item}，把{feature}的排在前面。",
    ],
    "brand_mix": [
        "我想看看{brand}的{brand_item}。",
        "{brand}的{brand_item}有国行版本吗？",
        "查下{brand}的{brand_item}寄到{place}的到手价。",
        "请对比{brand}两代{brand_item}有什么不同。",
        "{brand}的{brand_item}有{color}的吗？",
        "给我找个和{brand}的{brand_item}差不多的替代品。",
        "{brand}的{brand_item}预算{budget}元够吗？",
        "我在{place}，{brand}的{brand_item}能送到吗？",
        "搜{brand}官方的{brand_item}，优先有保修的。",
        "先记下{brand}的{brand_item}，等我比较完再买。",
    ],
    "numbers": [
        "{item}单件预算不超过{budget}元。",
        "我要{qty}件{item}，总共最多{budget}元。",
        "请查一下{item}，规格是{qty}号。",
        "{item}的型号是{model}，别搜成其他款。",
        "帮我比较{model}和{model2}两个型号。",
        "我在{place}，{qty}件{item}含运费一共多少？",
        "每件最多{budget}元，要同款{item}，{qty}件。",
        "{item}要{qty}套，预算是人民币{budget}元。",
        "找一下{model}的报价，别超过{budget}元。",
        "请查{qty}件{model}还有没有现货。",
    ],
    "corrections": [
        "要{item}，不要{color}的。",
        "{item}别寄{place}，改寄{place2}。",
        "刚才说错了，{item}是要{qty}件，不是{qty2}件。",
        "预算不是{old_budget}元，是{budget}元。",
        "我不要二手的{item}，只看全新的。",
        "不要{old_color}的{item}，改找{color}的。",
        "先比较{item}，不要下单。",
        "{model2}不用找了，查的是{model}。",
        "把{item}的数量改为{qty}件，刚才的数量作废。",
        "我要的{item}可以贵一点，但别超过{budget}元。",
    ],
    "acoustics": [
        "能听清吗，查一下{item}，收货地{place}。",
        "我在车站，想买{color}的{item}。",
        "我再说一遍，预算{budget}元，要{item}。",
        "周围声音有点大，帮我搜{brand}的{brand_item}。",
        "正在坐车，查一下{item}寄到{place}要多久。",
        "我要的是{model}这个型号，听清了吗？",
        "帮我找{qty}件{item}，预算{budget}元。",
        "外面风大，我说的是{item}，要{feature}的。",
        "看一下{color}的{item}，不是{old_color}。",
        "刚进地铁，把{item}的价格再报一次。",
    ],
}


def correction_gold(family, fields):
    """保存改口后应采用的值，特别区分“要”与“不要”。"""
    quantity = NUMBERS.index(fields["qty"]) + 1
    amount = [80, 120, 150, 200, 250, 300, 400, 500, 600, 800][
        BUDGETS.index(fields["budget"])
    ]
    return (
        {"excluded_color": fields["color"]},
        {"destination": fields["place2"], "excluded_destination": fields["place"]},
        {"quantity": quantity, "excluded_quantity": NUMBERS.index(fields["qty2"]) + 1},
        {"budget_cny": amount},
        {"condition": "全新", "excluded_condition": "二手"},
        {"color": fields["color"], "excluded_color": fields["old_color"]},
        {"allow_order": False},
        {"model": fields["model"], "excluded_model": fields["model2"]},
        {"quantity": quantity},
        {"max_budget_cny": amount},
    )[family]


def build():
    rows = []
    for category, templates in TEMPLATES.items():
        for family, template in enumerate(templates):
            for i in range(10):
                fields = dict(
                    item=PRODUCTS[i],
                    feature=FEATURES[(i + family) % 10],
                    place=PLACES[i],
                    place2=PLACES[(i + 1) % 10],
                    brand=BRANDS[i],
                    brand_item=BRAND_ITEMS[i],
                    budget=BUDGETS[(i + family) % 10],
                    old_budget=BUDGETS[(i + family + 1) % 10],
                    qty=NUMBERS[i],
                    qty2=NUMBERS[(i + 2) % 10],
                    color=COLORS[i],
                    old_color=COLORS[(i + 3) % 10],
                    model=f"X{family + 1}{i}",
                    model2=f"K{family + 1}{i}",
                )
                id_ = f"{category}-{family:02d}-{i:02d}"
                keys = [
                    key for _, key, _, _ in string.Formatter().parse(template) if key
                ]
                rows.append(
                    dict(
                        id=id_,
                        category=category,
                        family=f"{category}-{family:02d}",
                        split="dev" if family in (1, 6) else "holdout",
                        reference=template.format(**fields),
                        reference_terms={key: fields[key] for key in keys},
                        **(
                            {"expected_constraints": correction_gold(family, fields)}
                            if category == "corrections"
                            else {}
                        ),
                        audio=f"audio/{id_}.flac",
                        source="synthetic_melotts",
                        speed=[0.91, 1.0, 1.08, 1.14, 0.98][(i + family) % 5],
                        noise_snr_db=[7, 12, 18, 22, 28][i % 5]
                        if category == "acoustics"
                        else None,
                    )
                )
    assert len({r["reference"] for r in rows}) == len(rows) == 500
    return rows


if __name__ == "__main__":
    target = ROOT / "eval/speech/v1/cases.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in build()),
        encoding="utf8",
    )
