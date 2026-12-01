"""进程启动时的应用源文件指纹，用于评测定位被测服务版本。"""
from __future__ import annotations

import hashlib
from importlib import metadata
import commerce
import knowledge
from pathlib import Path


def app_source_fingerprint() -> str:
    root = Path(__file__).resolve().parents[1]
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix in {".py", ".yml", ".yaml"}:
            digest.update(path.relative_to(root).as_posix().encode())
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
    project = root.parent
    for path in sorted((project / 'packages/agent-core/src').rglob('*.py')):
        digest.update(path.relative_to(project).as_posix().encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    # 共享SDK或领域包可独立更新，运行证据必须绑定实际安装版本与源码。
    digest.update(b"dependency:commerce-service\0")
    digest.update(metadata.version('commerce-service').encode())
    digest.update(b"\0")
    package_root = Path(commerce.__file__).resolve().parent
    for path in sorted(package_root.rglob('*.py')):
        digest.update(('commerce/' + path.relative_to(package_root).as_posix()).encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    digest.update(b"dependency:category-knowledge-service\0")
    digest.update(metadata.version('category-knowledge-service').encode())
    digest.update(b"\0")
    knowledge_root = Path(knowledge.__file__).resolve().parent
    for path in sorted(knowledge_root.rglob('*.py')):
        digest.update(('knowledge/' + path.relative_to(knowledge_root).as_posix()).encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()
