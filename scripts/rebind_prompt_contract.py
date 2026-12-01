"""保留原 Prompt 全文，备份后导入当前工具契约下的本地候选；不发布、不改会话。"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import uuid

import yaml

from app.infrastructure.prompt_registry import PromptRegistry, PromptRegistryError, canonical, sha256, toolset_contract


def _read_original(path, contract, source_version=""):
    path = Path(path).resolve()
    if not path.is_file():
        raise PromptRegistryError("原 Prompt 注册表不存在，不能把新库当作旧版本迁移")
    registry = PromptRegistry(path, contract)
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        deployment = db.execute("SELECT * FROM prompt_deployments ORDER BY sequence DESC LIMIT 1").fetchone()
        if deployment is None:
            raise PromptRegistryError("原注册表没有部署，不能推断实际正文")
        if not source_version:
            if deployment["candidate"] and deployment["candidate_bps"] not in (0, 10000):
                raise PromptRegistryError("原部署正在分组实验，请明确 --source-version，不能擅自选择正文")
            source_version = deployment["candidate"] if deployment["candidate"] and deployment["candidate_bps"] == 10000 else deployment["baseline"]
        # 只为读取原不可变正文允许旧契约；内容完整性、撤销状态仍由注册表核验。
        original = registry._version(db, source_version, check_contract=False)
        protected = {table: sha256(canonical([tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY 1")]))
            for table in ("prompt_deployments", "prompt_assignments", "prompt_revocations")}
    return registry, original, protected


def inspect_rebind(path, contract, *, source_version=""):
    registry, original, _ = _read_original(path, contract, source_version)
    candidate = "p-" + sha256(canonical({"prompts": original["document"], "toolset": contract}))
    return {"registry": str(registry.path), "source_version": original["version_id"],
        "candidate_version": candidate, "prompt_document_sha256": sha256(canonical(original["document"])),
        "old_toolset_sha256": original["toolset_sha256"], "new_toolset_sha256": registry.contract_hash,
        "local_candidate_only": True, "deployment_published": False, "requires_new_sessions": True}


def prepare_rebind(path, contract, output_dir, *, source_version=""):
    registry, original, protected = _read_original(path, contract, source_version)
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, mode=0o700, exist_ok=False)
    backup = output_dir / "registry-before.sqlite3"
    with sqlite3.connect(registry.path.resolve().as_uri() + "?mode=ro", uri=True) as source:
        with sqlite3.connect(backup) as target:
            source.backup(target)
    backup.chmod(0o600)
    # 只在受限证据目录保存原文本，不向标准输出回显正文。
    exported = output_dir / "original-prompt.yml"
    exported.write_text(yaml.safe_dump(original["document"], allow_unicode=True, sort_keys=False))
    exported.chmod(0o600)
    version = registry.import_version(exported)
    if version["document"] != original["document"]:
        raise PromptRegistryError("重绑后的原 Prompt 正文不一致，停止使用候选")
    with sqlite3.connect(registry.path) as db:
        for table, expected in protected.items():
            actual = sha256(canonical(db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()))
            if actual != expected:
                raise PromptRegistryError("重绑期间原部署或会话发生变化，候选尚未发布，请人工核对")
    pinned = PromptRegistry(registry.path, contract, pinned_version=version["version_id"])
    if pinned.describe()["effective_version"]["version_id"] != version["version_id"]:
        raise PromptRegistryError("候选固定版本未通过当前工具契约校验")
    result = {"registry": str(registry.path), "source_version": original["version_id"],
        "candidate_version": version["version_id"], "prompt_document_sha256": sha256(canonical(original["document"])),
        "old_toolset_sha256": original["toolset_sha256"], "new_toolset_sha256": registry.contract_hash,
        "backup_path": str(backup), "backup_sha256": sha256(backup.read_bytes()),
        "local_candidate_only": True, "deployment_published": False, "requires_new_sessions": True,
        "protected_registry_tables_unchanged": True,
        "next_process_environment": {"PROMPT_PIN_VERSION": version["version_id"]},
        "release_status": "NOT_EVALUATED_FOR_PRODUCTION_RELEASE"}
    (output_dir / "rebind-report.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--source-version", default="")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--apply", action="store_true", help="备份并导入本地候选；不改变发布部署")
    args = parser.parse_args()
    # 只读取运行配置确定原 pin 和工具能力；不打印配置、提示词或任何凭据。
    from app.infrastructure.settings import load_settings
    settings = load_settings(require_llm_key=False)
    root = Path(__file__).resolve().parents[1]
    contract = toolset_contract(root, web_search_enabled=bool(settings.tavily_api_key))
    path = (args.data_dir or settings.data_dir) / "prompts/registry.sqlite3"
    source = args.source_version or settings.prompt_pin_version
    try:
        if args.apply:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
            output = args.output_dir or root / "runtime/backups/prompt-rebind" / stamp
            result = prepare_rebind(path, contract, output, source_version=source)
        else:
            result = inspect_rebind(path, contract, source_version=source)
    except (PromptRegistryError, OSError, sqlite3.Error) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
