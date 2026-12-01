# 按小类选取 Globex 评测集

业务集每个小类恰有 100 条。补充检索中，同语和跨语原本已超过这个数量，保留原有查询后，两种模式现在也各有 100 种不同问法。历史数据继续使用原路径与原命令。以下命令以工程根目录为工作目录。

| 专项 | 小类及数量 | 切分或变体口径 |
| --- | --- | --- |
| [选购 Agent](commerce-100/agent_cases.yaml) | 推荐、比价、订单、多轮记忆、工具失败、安全、长上下文各 100，共 700 | 每类开发 70、发布 30。订单含测试规格、金额、地址及模拟确认动作 |
| [商品检索](commerce-100/product_retrieval.jsonl) | 字面、语义、组合约束、无结果各 100，共 400 | 每类 70/30，同款商品不跨切分。空结果按全部可售 SKU 复核 |
| [品类知识](commerce-100/knowledge_retrieval.jsonl) | 单文档、跨文档、不可答、冲突或过期各 100，共 400 | 每类 70/30，金标文档不跨切分 |
| [Skill](learning/skill-cases-v2.json) 和 [扩展安全](extensions/v1/suite.json) | 两套各 6 类，各类已有 100 条 | Skill 共 240/360，扩展安全共 360/240 |
| [Harness](harness/balanced-100/suite.json) | 上下文 40、Agent 工作流 8、缓存重放 3、Skill 目录重放 3，共 54 个家族，每家族 100 个用例 | 每家族包含原题及 99 组参数变体，保持原模板归属，共开发 2,100、留出 3,300 |
| [补充业务检索](retrieval-100/product_retrieval.jsonl) | 意图、规格、无结果各 100，共 300 | 沿用原家族切分，开发 75、留出 225 |
| [语义改写](retrieval-100/semantic_paraphrases.jsonl) | 直接名称、同义表达、使用场景各 100，共 300 | 100 组配对，每组三种问法共享金标。目的地变化时按目录重算可售同款 |
| [多语言检索](retrieval-100/multilingual_retrieval.jsonl) | 同语 236 条、跨语 484 条 | 每种模式内部各有 100 种不同查询。不同平台／语料切片分别计分 |
| [语音输入](speech/v1/cases.jsonl) | 普通选购、中英品牌、预算数量型号、否定改口、声学干扰各 100，共 500 | 每类开发 20、留出 80，按句型家族隔离。均为单说话人合成语音，声学干扰组改变信噪比和语速；真人口音覆盖尚待采集 |

Harness 的参数变体改变商品事实、预算、库存、确认数量、申请地址、Skill 标题或重放中的预算序列。相同模板仍共享测试目标。实际模型运行次数另按策略数和重复数计算。

## 使用

检查业务金标、分桶、跨集泄漏和原始基准指纹：

```bash
uv run python -m scripts.eval.check_balanced
uv run python -m scripts.eval.validate_datasets
```

选取正式发布集，用现有评测器先核对选集。`--dry-run` 的报告状态是 `NOT_RUN`。需要评质量时，指定对应的隔离服务，去掉该参数，并将报告写入新的目录。

```bash
uv run python -m scripts.eval_regression --cases eval/commerce-100/agent_cases.yaml --split release --dry-run --report-dir runtime/eval-agent-preview
uv run python -m scripts.eval.run_product_recall --dataset eval/commerce-100/product_retrieval.jsonl --split release --dry-run --report-dir runtime/eval-product-preview
uv run python -m scripts.eval.run_category_recall --dataset eval/commerce-100/knowledge_retrieval.jsonl --split release --formal-gates --dry-run --report-dir runtime/eval-knowledge-preview
```

扩展 Harness 通过 `--suite eval/harness/balanced-100/suite.json` 选择。下例只跑离线契约，`smoke`、`dev` 和 `release` 档位会调用模型。全量发布涉及 3,300 道留出题，两种策略各跑三次即为 19,800 个场景运行。

```bash
uv run python -m scripts.eval.harness run --suite eval/harness/balanced-100/suite.json --profile contracts --output eval/verification/balanced-contract-check
uv run python -m scripts.eval.retrieval_v2 --balanced --split dev --output eval/verification/balanced-retrieval-dev
uv run python -m scripts.eval.retrieval_multilingual --balanced --output eval/verification/balanced-multilingual
```

全目录三路对照使用 `scripts.eval.full_catalog_retrieval --balanced`。语音文件核验、CER 评分和合成来源见[语音数据说明](speech/v1/README.md)。

## 重建文本与场景

```bash
uv run python -m scripts.generate_eval_balanced
uv run python -m scripts.generate_retrieval_balanced
uv run python -m scripts.generate_harness_balanced
python3 scripts/eval/speech/build.py
```

原 300 条业务集、48 场景 Harness 主集、缓存与 Skill 旧套件、检索 v2/v3 和单段公开语音的历史结果保留。新集继承旧题时对重复问句去重，剔除仍有更便宜可售规格的错误空结果题，再按照各类配额补齐。2026-11-07 的[矩阵校验](verification/2026-11-07-balanced-100/matrix.json)和[语音冒烟](verification/2026-11-07-balanced-100/speech-smoke.json)均单独归档。
