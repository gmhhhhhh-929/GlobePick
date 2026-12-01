"""仅在内存中检查扩展包，不解压到宿主，不执行安装脚本。"""
from __future__ import annotations

import io
import json
from pathlib import PurePosixPath
import stat
import unicodedata
import zipfile

from app.domain.extensions import ExtensionManifest

MAX_UPLOAD = 10 * 1024 * 1024
MAX_EXPANDED = 50 * 1024 * 1024
MAX_FILES = 500


def inspect_skill_markdown(data: bytes) -> ExtensionManifest:
    """兼容 SKILL.md 的名称、描述和正文；不加载脚本或额外权限。"""
    import yaml
    if len(data) > 64 * 1024:
        raise ValueError("SKILL.md 不能超过 64 KiB")
    try:
        text = data.decode("utf-8-sig")
        lines = text.splitlines()
        if not lines or lines[0].strip() != "---":
            raise ValueError("SKILL.md 需要包含 name、description 的 YAML 头部")
        end = next(i for i, line in enumerate(lines[1:], 1) if line.strip() == "---")
        header = yaml.safe_load("\n".join(lines[1:end]))
        if not isinstance(header, dict) or set(header) - {"name", "description", "license", "compatibility", "metadata"}:
            raise ValueError("不支持该 Skill 的权限或执行字段，请移除后重试")
        return ExtensionManifest(kind="skill", name=header.get("name", ""), description=header.get("description", ""), body="\n".join(lines[end + 1:]).strip())
    except (UnicodeError, StopIteration, yaml.YAMLError) as exc:
        raise ValueError("SKILL.md 格式无效，需使用 UTF-8 和完整 YAML 头部") from exc


def inspect_extension_zip(data: bytes) -> tuple[ExtensionManifest, dict[str, bytes]]:
    if len(data) > MAX_UPLOAD:
        raise ValueError("压缩包不能超过 10 MiB")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_FILES:
                raise ValueError("压缩包最多包含 500 个条目")
            files: dict[str, bytes] = {}
            seen: set[str] = set()
            regular_paths: set[str] = set()
            total = 0
            for item in entries:
                name = item.filename
                path = PurePosixPath(name)
                normalized = unicodedata.normalize("NFC", name).rstrip("/").casefold()
                if (not name or name.startswith("/") or "\\" in name or ":" in name or "\x00" in name
                        or any(part in {".", "..", ""} for part in name.rstrip("/").split("/"))
                        or len(path.parts) > 8 or len(name) > 240 or normalized in seen):
                    raise ValueError("压缩包包含不安全或重复的路径")
                seen.add(normalized)
                parents = [str(p) for p in PurePosixPath(normalized).parents if str(p) != "."]
                if any(p in regular_paths for p in parents) or (not item.is_dir() and any(p.startswith(normalized + "/") for p in seen)):
                    raise ValueError("压缩包文件与目录路径冲突")
                mode = item.external_attr >> 16
                if stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR} or item.flag_bits & 1:
                    raise ValueError("不接受链接、特殊文件或加密条目")
                if item.is_dir():
                    continue
                regular_paths.add(normalized)
                if path.suffix.lower() in {".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar"}:
                    raise ValueError("不接受嵌套压缩包")
                if item.file_size > MAX_EXPANDED - total or item.file_size > max(item.compress_size, 1) * 150:
                    raise ValueError("解压大小或压缩比例超限")
                with archive.open(item) as stream:
                    value = stream.read(MAX_EXPANDED - total + 1)
                total += len(value)
                if total > MAX_EXPANDED:
                    raise ValueError("展开数据超过 50 MiB")
                files[name] = value
            if "globex-extension.json" not in files:
                if "globex.plugin.json" not in files:
                    raise ValueError("包根目录缺少 globex-extension.json 或 globex.plugin.json")
                manifest = load_path_manifest(files)
                files["globex-extension.json"] = manifest.model_dump_json().encode()
            elif "globex.plugin.json" in files:
                raise ValueError("包不能同时提供两份入口清单")
            if len(files["globex-extension.json"]) > 256 * 1024:
                raise ValueError("扩展声明过大")
            manifest = ExtensionManifest.model_validate(json.loads(files["globex-extension.json"]))
            for component in manifest.components or [manifest]:
                if any(script.entrypoint not in files for script in component.scripts):
                    raise ValueError("Skill 脚本入口不在上传包中")
                if component.entrypoint and (component.entrypoint not in files or not component.entrypoint.endswith((".py", ".js", ".mjs"))):
                    raise ValueError("程序入口必须是包内已有的 Python 或 JavaScript 文件")
            return manifest, files
    except (zipfile.BadZipFile, UnicodeError, json.JSONDecodeError, RuntimeError) as exc:
        raise ValueError("扩展包无效或无法读取") from exc


def load_path_manifest(files):
    """解析路径式插件包，所有文件仍在内存中，不执行安装器或依赖脚本。"""
    from pydantic import BaseModel, ConfigDict, Field
    class Paths(BaseModel):
        model_config = ConfigDict(extra="forbid")
        skills: list[str] = Field(default_factory=list,max_length=20)
        connectors: list[str] = Field(default_factory=list,max_length=20)
        agents: list[str] = Field(default_factory=list,max_length=20)
    class Package(BaseModel):
        model_config = ConfigDict(extra="forbid")
        schema_version: int = Field(default=1,ge=1,le=1)
        name: str = Field(min_length=1,max_length=80)
        display_name: str = Field(default="",max_length=80)
        description: str = Field(default="",max_length=400)
        version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
        components: Paths
        license: str = Field(default="",max_length=100)
        homepage: str = Field(default="",max_length=500)
    if len(files["globex.plugin.json"])>65536:
        raise ValueError("插件清单过大")
    package = Package.model_validate_json(files["globex.plugin.json"])
    components,seen = [],set()
    for kind,paths in (("skill",package.components.skills),("connector",package.components.connectors),("agent",package.components.agents)):
        for path in paths:
            if path not in files or path in seen or len(files[path])>65536:
                raise ValueError("组件路径缺失、重复或过大")
            seen.add(path)
            value = inspect_skill_markdown(files[path]) if kind=="skill" else ExtensionManifest.model_validate_json(files[path])
            if value.kind!=kind:
                raise ValueError("组件类型与清单不一致")
            components.append(value)
    return ExtensionManifest(kind="plugin",name=package.display_name or package.name,
        description=package.description or package.name+" "+package.version,components=components,
        license=package.license,homepage=package.homepage)
