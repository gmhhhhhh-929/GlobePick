"""同正文工具契约重绑仅生成本地候选，不修改发布与历史会话。"""
import json
import sqlite3

import pytest
import yaml

from app.infrastructure.prompt_registry import PromptRegistry, PromptContractChanged, PromptRegistryError, canonical, sha256


def seed(tmp_path):
    document = {"main_agent": {"name": "main", "system_prompt": "合成基线正文"},
        "sub_agents": {"search": {"name": "search", "system_prompt": "合成检索正文"},
                       "trade": {"name": "trade", "system_prompt": "合成交易正文"}}}
    source = tmp_path / "synthetic.yml"
    source.write_text(yaml.safe_dump(document, allow_unicode=True))
    path = tmp_path / "prompts.sqlite3"
    old = PromptRegistry(path, {"schema": 1, "tools": "old"})
    version = old.bootstrap(source)["effective_version"]["version_id"]
    old._assign("existing-session", "synthetic-buyer")
    return old, version, document, source


def test_rebind_copies_identical_document_and_backs_up_before_import_without_publishing(tmp_path):
    from scripts.rebind_prompt_contract import prepare_rebind
    old, version, document, _ = seed(tmp_path)
    contract = {"schema": 1, "tools": "current"}
    with sqlite3.connect(old.path) as db:
        deployments = db.execute("SELECT * FROM prompt_deployments").fetchall()
        assignments = db.execute("SELECT * FROM prompt_assignments").fetchall()
    result = prepare_rebind(old.path, contract, tmp_path / "evidence")
    assert result["source_version"] == version
    assert result["candidate_version"] != version
    assert result["prompt_document_sha256"] == sha256(canonical(document))
    assert result["local_candidate_only"] is True and result["deployment_published"] is False
    with sqlite3.connect(result["backup_path"]) as backup:
        assert backup.execute("SELECT count(*) FROM prompt_versions").fetchone()[0] == 1
    with sqlite3.connect(old.path) as db:
        assert db.execute("SELECT * FROM prompt_deployments").fetchall() == deployments
        assert db.execute("SELECT * FROM prompt_assignments").fetchall() == assignments
        assert db.execute("SELECT count(*) FROM prompt_versions").fetchone()[0] == 2
    pinned = PromptRegistry(old.path, contract, pinned_version=result["candidate_version"])
    assert pinned.describe()["effective_version"]["version_id"] == result["candidate_version"]
    assert pinned._assign("new-validation-session", "synthetic-buyer")["document"] == document
    with pytest.raises(PromptContractChanged): pinned._assign("existing-session", "synthetic-buyer")
    assert "合成基线正文" not in json.dumps(result, ensure_ascii=False)


def test_explicit_original_pin_is_preserved_instead_of_deployment_baseline(tmp_path):
    from scripts.rebind_prompt_contract import prepare_rebind
    old, baseline, document, source = seed(tmp_path)
    document["main_agent"]["system_prompt"] = "合成已固定版本正文"
    source.write_text(yaml.safe_dump(document, allow_unicode=True))
    pinned = old.import_version(source)["version_id"]
    result = prepare_rebind(old.path, {"schema": 1, "tools": "current"}, tmp_path / "evidence", source_version=pinned)
    assert result["source_version"] == pinned and pinned != baseline
    registry = PromptRegistry(old.path, {"schema": 1, "tools": "current"}, pinned_version=result["candidate_version"])
    assert registry._assign("new", "synthetic-buyer")["document"] == document


def test_missing_or_revoked_original_never_creates_replacement(tmp_path):
    from scripts.rebind_prompt_contract import prepare_rebind
    old, version, _, _ = seed(tmp_path)
    old.revoke(version, "合成撤销")
    with pytest.raises(PromptRegistryError): prepare_rebind(old.path, {"tools": "current"}, tmp_path / "evidence")
    with sqlite3.connect(old.path) as db:
        assert db.execute("SELECT count(*) FROM prompt_versions").fetchone()[0] == 1
