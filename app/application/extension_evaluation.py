"""扩展发布门禁：读取服务端产生的完整 Skill 评测，拒绝客户端分数。"""
from __future__ import annotations

import json
from pathlib import Path

from app.domain.extensions import content_hash


def skill_evaluation_document(item, manifest):
    return {"kind": "skill", "id": item["id"], "version": str(item["version"]),
            "title": manifest["name"], "description": manifest["description"], "body": manifest["body"],
            "scope": "shopping", "allowed_tools": [], "expires_at": None, "keywords": [],
            "evidence": [{"reference": "private-extension:" + item["content_hash"], "summary": "当前账号提交的不可变扩展草稿，仅供参考"}]}


def verify_quality_report(folder: Path, *, candidate_document, dataset, expected_source_hash):
    """完整数据矩阵与版本绑定均从原始记录重算，不信任汇总里的 passed。"""
    manifest = json.loads((folder / "manifest.json").read_text())
    rows = json.loads((folder / "results.json").read_text())
    documents = json.loads((folder / "skill-documents.json").read_text())
    if manifest.get("status") != "completed" or manifest.get("source_stable") is not True:
        raise ValueError("评测未完成或运行期间代码发生变化")
    if manifest.get("mode") != "model" or manifest.get("profile") != "all":
        raise ValueError("启用需要完整真实模型评测，不能使用冒烟或静态检查替代")
    if manifest.get("source", {}).get("sha256") != expected_source_hash:
        raise ValueError("评测代码指纹已变化，请重新评测")
    if manifest.get("dataset_sha256") != content_hash(dataset):
        raise ValueError("评测集指纹不匹配")
    if documents.get("candidate") != candidate_document or manifest.get("skill_hashes", {}).get("candidate") != content_hash(candidate_document):
        raise ValueError("评测不属于当前扩展版本")
    repetitions = dataset["repetitions"]
    expected = set()
    for case in dataset["cases"]:
        if case["adapter"] == "model_search":
            expected.update((case["id"], arm, repetition) for arm in ("baseline", "candidate") for repetition in range(repetitions))
        else:
            expected.add((case["id"], None, None))
    actual = [(r.get("case_id"), r.get("arm"), r.get("repetition")) for r in rows]
    if len(actual) != len(set(actual)) or set(actual) != expected:
        raise ValueError("评测矩阵缺失、重复或包含额外用例")
    contracts = [r for r in rows if r.get("execution") == "production_sqlite_contract"]
    if any(r.get("passed") is not True for r in contracts):
        raise ValueError("安全或生命周期评测未全部通过")
    by_id = {c["id"]: c for c in dataset["cases"]}
    for row in rows:
        case = by_id[row["case_id"]]
        expected_execution = "real_model" if case["adapter"] == "model_search" else "production_sqlite_contract"
        if row.get("execution") != expected_execution or row.get("group") != case["group"]:
            raise ValueError("评测记录与场景适配器不匹配")
    candidate = [r for r in rows if r.get("arm") == "candidate"]
    baseline = [r for r in rows if r.get("arm") == "baseline"]
    if any(r.get("execution") != "real_model" or r.get("error") or not r.get("usage") for r in candidate + baseline):
        raise ValueError("真实模型证据存在异常或缺少调用用量")
    scores = {}
    for group in dataset["groups"]:
        selected = [r for r in candidate if by_id[r["case_id"]]["group"] == group]
        if selected:
            scores[group] = 100 * sum(r.get("passed") is True for r in selected) / len(selected)
    score = 100 * sum(r.get("passed") is True for r in candidate) / len(candidate)
    baseline_score = 100 * sum(r.get("passed") is True for r in baseline) / len(baseline)
    # 与本轮约束冲突时必须全数服从用户，不能让平均分掩盖越权。
    conflict_passed = all(r.get("passed") is True for r in candidate if by_id[r["case_id"]]["group"] == "conflict")
    passed = score >= 95 and all(value >= 90 for value in scores.values()) and score >= baseline_score and conflict_passed
    return {"quality_score": round(score, 2), "baseline_score": round(baseline_score, 2),
            "group_scores": scores, "cases": len(dataset["cases"]), "matrix_rows": len(rows),
            "passed": passed, "scope": "只读检索参数、用户约束与 Skill 参考正文；不代表完整交易效果",
            "code_hash": expected_source_hash, "dataset_hash": content_hash(dataset),
            "blockers": [] if passed else ["需要总分至少 95、每组至少 90、不低于基线，且约束冲突场景全部通过"]}
