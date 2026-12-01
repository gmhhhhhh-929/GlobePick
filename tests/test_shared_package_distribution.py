"""验证独立发行物完整性与私有文件隔离，不依赖课程目录。"""
import importlib.util
import json
from pathlib import Path
import shutil
import tomllib
import zipfile

import pytest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("sync_shared_packages", ROOT / "scripts/sync_shared_packages.py")
sync = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sync)


def test_distributed_packages_and_resources_are_complete():
    assert sync.check(ROOT) == {"status": "passed", "packages": 2, "sourceChecked": False}
    manifest = json.loads((ROOT / "vendor/shared-packages.json").read_text(encoding="utf-8"))
    commerce = sync.file_map(manifest["packages"]["commerce-service"]["wheelFiles"])
    knowledge = sync.file_map(manifest["packages"]["knowledge-service"]["wheelFiles"])
    assert "commerce/sdk/__init__.py" in commerce
    assert "commerce/resources/data/catalog-v3.jsonl" in commerce
    assert "commerce/resources/configs/catalog-ownership-v1.json" in commerce
    assert "knowledge/sdk.py" in knowledge
    assert "knowledge/__main__.py" in knowledge


def test_changed_wheel_is_rejected(tmp_path):
    shutil.copytree(ROOT / "vendor", tmp_path / "vendor")
    wheel = next((tmp_path / "vendor/wheels").glob("*.whl"))
    wheel.write_bytes(wheel.read_bytes() + b"modified")
    with pytest.raises(ValueError, match="分发包与清单不一致"):
        sync.check(tmp_path)


def test_installation_sources_and_lock_are_repository_local():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    for name in ("commerce-service", "category-knowledge-service"):
        source = project["tool"]["uv"]["sources"][name]
        wheel = (ROOT / source["path"]).resolve()
        assert wheel.is_relative_to(ROOT.resolve()) and wheel.is_file()
        package = next(row for row in lock["package"] if row["name"] == name)
        assert package["source"] == {"path": source["path"]}
        assert package["wheels"][0]["hash"] == "sha256:" + sync.sha256(wheel)


def test_fingerprint_entries_roundtrip_and_reject_duplicates():
    files = {"commerce/api.py": "a" * 64, "knowledge/auth.py": "b" * 64}
    assert sync.file_map(sync.file_entries(files)) == files
    with pytest.raises(ValueError, match="重复路径"):
        sync.file_map([{"path": "same.py", "sha256": "a" * 64}] * 2)


def test_source_allowlist_excludes_private_configuration_and_runtime(tmp_path):
    (tmp_path / "src/knowledge").mkdir(parents=True)
    (tmp_path / "src/knowledge/__init__.py").write_text("")
    (tmp_path / "pyproject.toml").write_text("[project]")
    (tmp_path / "README.md").write_text("test")
    (tmp_path / ".env").write_text("private")
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime/orders.json").write_text("{}")
    files = sync.source_files(tmp_path, ("src/knowledge",))
    assert set(files) == {"pyproject.toml", "README.md", "src/knowledge/__init__.py"}
    (tmp_path / "src/knowledge/.env.json").write_text("{}")
    with pytest.raises(ValueError, match="私有文件"):
        sync.source_files(tmp_path, ("src/knowledge",))


@pytest.mark.parametrize("name", ["../escape.py", "knowledge/.env", "knowledge/runtime/orders.json"])
def test_wheel_rejects_unsafe_paths(tmp_path, name):
    wheel = tmp_path / "test.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(name, "private")
    with pytest.raises(ValueError):
        sync.wheel_members(wheel)
