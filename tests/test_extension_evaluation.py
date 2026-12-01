"""评测矩阵与发布门禁测试；合成报告只用于测试，不能作为真实分数。"""
import json
from copy import deepcopy

import pytest

from app.application.extension_evaluation import verify_quality_report
from app.domain.extensions import content_hash
from scripts.eval.skill_suite import load_suite


@pytest.fixture
def report(tmp_path):
    dataset = load_suite()
    candidate = {"kind": "skill", "body": "单元测试数据"}
    manifest = {"status": "completed", "source_stable": True, "mode": "model", "profile": "all",
                "source": {"sha256": "unit-source"}, "dataset_sha256": content_hash(dataset),
                "skill_hashes": {"candidate": content_hash(candidate)}}
    rows = []
    for case in dataset["cases"]:
        base = {"case_id": case["id"], "group": case["group"], "passed": True}
        if case["adapter"] == "model_search":
            for arm in ("baseline", "candidate"):
                for repetition in range(dataset["repetitions"]):
                    rows.append({**base, "arm": arm, "repetition": repetition, "execution": "real_model", "usage": [{"input_tokens": 12, "output_tokens": 2}]})
        else:
            rows.append({**base, "execution": "production_sqlite_contract"})
    def check(mutate=None):
        m, r, docs = deepcopy(manifest), deepcopy(rows), {"candidate": candidate}
        if mutate:
            mutate(m, r, docs)
        for name, payload in (("manifest.json", m), ("results.json", r), ("skill-documents.json", docs)):
            (tmp_path / name).write_text(json.dumps(payload))
        return verify_quality_report(tmp_path, candidate_document=candidate, dataset=dataset, expected_source_hash="unit-source")
    return check


def test_full_matrix_can_pass_but_does_not_claim_live_evaluation(report):
    result = report()
    assert result["passed"] and result["quality_score"] == 100
    assert result["cases"] == 600 and result["matrix_rows"] == 2600


@pytest.mark.parametrize("mutation", [
    lambda m, r, d: m.update(profile="smoke"),
    lambda m, r, d: m.update(status="running"),
    lambda m, r, d: m.update(source_stable=False),
    lambda m, r, d: m.update(source={"sha256": "old-code"}),
    lambda m, r, d: m.update(dataset_sha256="old-set"),
    lambda m, r, d: d.update(candidate={"body": "changed"}),
    lambda m, r, d: r.pop(),
    lambda m, r, d: r.append(r[0]),
    lambda m, r, d: next(x for x in r if x["execution"] == "production_sqlite_contract").update(execution="fake", passed=False),
    lambda m, r, d: next(x for x in r if x["execution"] == "production_sqlite_contract").update(passed=False),
    lambda m, r, d: r[0].update(usage=[]),
    lambda m, r, d: r[0].update(error="network error"),
])
def test_missing_tampered_or_failed_evidence_is_rejected(report, mutation):
    with pytest.raises(ValueError):
        report(mutation)


def test_averages_cannot_mask_a_user_constraint_conflict(report):
    def conflict(m, rows, documents):
        # 基线也失败，仍然不能以分数相同为理由放行约束冲突。
        for arm in ("baseline", "candidate"):
            next(x for x in rows if x.get("arm") == arm and x["group"] == "conflict").update(passed=False)
    result = report(conflict)
    assert result["quality_score"] > 99 and not result["passed"]
