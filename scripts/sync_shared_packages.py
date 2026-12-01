"""从公共工程构建受控分发包；独立 clone 只校验包，不需要课程目录。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib
import zipfile


PROJECT = Path(__file__).resolve().parents[1]
PACKAGES = {
    "commerce-service": ("src/commerce", "commerce_service"),
    "knowledge-service": ("src/knowledge",),
}
SUFFIXES = {".py", ".json", ".jsonl", ".png", ".md"}
MANIFEST = "shared-packages.json"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_files(source: Path, roots: tuple[str, ...]) -> dict[str, str]:
    """白名单仅包含构建描述、代码与包内资源，不复制运行态目录。"""
    files = {}
    for relative in ("pyproject.toml", "README.md"):
        path = source / relative
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"缺少普通源文件：{relative}")
        files[relative] = sha256(path)
    for relative in roots:
        directory = source / relative
        if not directory.is_dir() or directory.is_symlink():
            raise ValueError(f"缺少源码目录：{relative}")
        for path in sorted(directory.rglob("*")):
            if path.is_symlink():
                raise ValueError(f"分发目录不允许符号链接：{path.relative_to(source)}")
            if path.is_file() and path.suffix in SUFFIXES and "__pycache__" not in path.parts:
                if path.name.startswith(".") or any(x in {"runtime", "secrets", ".secrets"} for x in path.parts):
                    raise ValueError(f"分发目录含私有文件：{path.relative_to(source)}")
                files[path.relative_to(source).as_posix()] = sha256(path)
    return dict(sorted(files.items()))


def tree_hash(files: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def file_entries(files: dict[str, str]) -> list[dict[str, str]]:
    return [{"path": path, "sha256": digest} for path, digest in sorted(files.items())]


def file_map(entries: list[dict[str, str]]) -> dict[str, str]:
    """路径和摘要分字段记录，避免源码文件名被误识别为凭据字段。"""
    if not isinstance(entries, list):
        raise ValueError("文件指纹须为路径与摘要组成的数组")
    result = {}
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) != {"path", "sha256"}
                or not isinstance(entry["path"], str) or not isinstance(entry["sha256"], str)
                or len(entry["sha256"]) != 64 or any(c not in "0123456789abcdef" for c in entry["sha256"])
                or entry["path"] in result):
            raise ValueError("文件指纹格式无效或存在重复路径")
        result[entry["path"]] = entry["sha256"]
    return dict(sorted(result.items()))


def wheel_members(path: Path) -> dict[str, str]:
    with zipfile.ZipFile(path) as archive:
        files = {}
        for entry in archive.infolist():
            parts = Path(entry.filename).parts
            if entry.is_dir():
                continue
            if entry.filename.startswith("/") or ".." in parts or "\\" in entry.filename:
                raise ValueError("分发包路径非法")
            if any(p.startswith(".env") or p in {"runtime", "secrets", ".secrets", "__pycache__"} for p in parts):
                raise ValueError("分发包含运行数据或私有配置")
            if entry.filename in files:
                raise ValueError("分发包含重复文件")
            files[entry.filename] = hashlib.sha256(archive.read(entry)).hexdigest()
        return dict(sorted(files.items()))


def check(project: Path = PROJECT, source_root: Path | None = None) -> dict:
    vendor = project / "vendor"
    manifest = json.loads((vendor / MANIFEST).read_text(encoding="utf-8"))
    if manifest.get("schemaVersion") != 2 or set(manifest["packages"]) != set(PACKAGES):
        raise ValueError("公共包清单结构不匹配")
    for name, entry in manifest["packages"].items():
        filename = entry["wheel"]
        if Path(filename).name != filename or not filename.endswith(".whl"):
            raise ValueError("公共包文件名非法")
        path = vendor / "wheels" / filename
        sources = file_map(entry["sourceFiles"])
        members = file_map(entry["wheelFiles"])
        if sha256(path) != entry["wheelSha256"] or wheel_members(path) != members:
            raise ValueError(f"{name} 分发包与清单不一致，请重新同步")
        if tree_hash(sources) != entry["sourceTreeSha256"]:
            raise ValueError(f"{name} 源文件指纹清单不一致")
        if source_root is not None and source_files(source_root / name, PACKAGES[name]) != sources:
            raise ValueError(f"{name} 公共源码已有变化，请重新同步、更新锁文件并验证")
    return {"status": "passed", "packages": len(manifest["packages"]), "sourceChecked": source_root is not None}


def build(source_root: Path, project: Path = PROJECT, *, offline: bool = False) -> dict:
    uv = shutil.which("uv")
    if not uv:
        raise ValueError("需要安装 uv 才能构建公共包")
    manifest = {"schemaVersion": 2, "sourceOfTruth": "公共工程/", "packages": {}}
    with tempfile.TemporaryDirectory(prefix="globex-shared-packages-") as temporary:
        staging = Path(temporary)
        output = staging / "wheels"
        for name, roots in PACKAGES.items():
            source = source_root / name
            files = source_files(source, roots)
            target = staging / name
            for relative in files:
                destination = target / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source / relative, destination)
            metadata = tomllib.loads((target / "pyproject.toml").read_text(encoding="utf-8"))["project"]
            command = [uv, "build", "--wheel", "--out-dir", str(output), str(target)]
            if offline:
                command.append("--offline")
            subprocess.run(command, check=True, env=dict(os.environ, SOURCE_DATE_EPOCH="1704067200", PYTHONUTF8="1"))
            prefix = metadata["name"].replace("-", "_") + "-" + metadata["version"]
            matches = list(output.glob(prefix + "-*.whl"))
            if len(matches) != 1:
                raise ValueError(f"{name} 未生成唯一分发包")
            wheel = matches[0]
            manifest["packages"][name] = {
                "distribution": metadata["name"], "version": metadata["version"],
                "source": "公共工程/" + name, "sourceFiles": file_entries(files), "sourceTreeSha256": tree_hash(files),
                "wheel": wheel.name, "wheelSha256": sha256(wheel), "wheelFiles": file_entries(wheel_members(wheel)),
            }
        vendor = project / "vendor"
        destination = vendor / "wheels"
        destination.mkdir(parents=True, exist_ok=True)
        for entry in manifest["packages"].values():
            shutil.copyfile(output / entry["wheel"], destination / entry["wheel"])
        (vendor / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return check(project, source_root)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, help="公共工程目录；构建时必填，不自动搜索本机源码")
    parser.add_argument("--check", action="store_true", help="校验现有分发包；提供源码目录时同时检查是否过期")
    parser.add_argument("--offline", action="store_true", help="仅使用本机已有构建依赖")
    args = parser.parse_args()
    if not args.check and args.source_root is None:
        parser.error("构建需要显式 --source-root /路径/公共工程")
    try:
        result = check(source_root=args.source_root) if args.check else build(args.source_root, offline=args.offline)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"公共包同步失败：{exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
