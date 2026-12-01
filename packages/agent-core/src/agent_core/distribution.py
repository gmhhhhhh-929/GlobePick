"""源码指纹与三方升级：保留学员修改，有冲突时不写入任何文件。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import tempfile

EXCLUDED = {'.git', '.venv', '__pycache__', '.pytest_cache', 'node_modules', 'runtime', 'dist', 'eval', 'history', 'research', '*.egg-info'}
SUFFIXES = {'.py', '.toml', '.json', '.yaml', '.yml', '.md', '.txt', '.lock'}


def source_manifest(root: str | Path) -> dict:
    root = Path(root).resolve()
    hashes = {}
    for path in sorted(root.rglob('*')):
        relative = path.relative_to(root)
        if any(p in EXCLUDED or p.endswith('.egg-info') for p in relative.parts):
            continue
        if path.is_symlink():
            raise ValueError('源码中不允许符号链接：' + relative.as_posix())
        if path.suffix not in SUFFIXES or path.name.startswith('.env'):
            continue
        if path.is_file():
            hashes[relative.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    digest = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
    return {'schemaVersion': 'agent-core-source-v1', 'sha256': digest, 'files': hashes}


def sync_vendor(upstream: str | Path, vendor: str | Path, lock: str | Path, *, apply=False) -> dict:
    upstream, vendor, lock = Path(upstream).resolve(), Path(vendor).resolve(), Path(lock).resolve()
    if upstream == vendor or upstream.is_relative_to(vendor) or vendor.is_relative_to(upstream):
        raise ValueError('上游与交付目录必须互相独立')
    latest = source_manifest(upstream)
    local = source_manifest(vendor) if vendor.exists() else {'files': {}}
    baseline = json.loads(lock.read_text())['upstream']['files'] if lock.exists() else {}
    conflicts, writes, deletes, preserved = [], [], [], []
    for name in sorted(set(baseline) | set(latest['files']) | set(local['files'])):
        rel = PurePosixPath(name)
        if rel.is_absolute() or '..' in rel.parts or '\\' in name:
            raise ValueError('源码清单路径无效')
        b, l, u = baseline.get(name), local['files'].get(name), latest['files'].get(name)
        if l == u:
            continue
        if l == b:
            (deletes if u is None else writes).append(name)
        elif u == b:
            preserved.append(name)
        else:
            conflicts.append(name)
    report = {'applied': False, 'conflicts': conflicts, 'writes': writes, 'deletes': deletes,
              'preserved': preserved, 'upstreamHash': latest['sha256'], 'localHash': local.get('sha256')}
    if not apply or conflicts:
        return report
    vendor.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix='.agent-core-sync-', dir=vendor.parent))
    backup = stage.with_name(stage.name + '-previous')
    try:
        if vendor.exists():
            shutil.copytree(vendor, stage, dirs_exist_ok=True)
        for name in deletes:
            (stage / name).unlink(missing_ok=True)
        for name in writes:
            target = stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((upstream / name).read_bytes())
        # 上游读取期间被编辑则停止，避免锁定一个实际上没有交付的版本。
        if source_manifest(upstream) != latest:
            raise ValueError('同步期间上游源码改变，请重试')
        lock.parent.mkdir(parents=True, exist_ok=True)
        next_lock = lock.with_suffix('.tmp')
        next_lock.write_text(json.dumps({'schemaVersion': 'agent-core-vendor-v1', 'version': '0.1.0',
                                        'upstream': latest, 'localModified': bool(preserved)}, ensure_ascii=False, indent=2))
        if vendor.exists():
            vendor.rename(backup)
        try:
            stage.rename(vendor)
            next_lock.replace(lock)
        except BaseException:
            shutil.rmtree(vendor, ignore_errors=True)
            if backup.exists():
                backup.rename(vendor)
            raise
        report['applied'] = True
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        # 恢复本身失败时保留备份，不能销毁最后一份学员源码。
        if report['applied']:
            shutil.rmtree(backup, ignore_errors=True)
    return report
