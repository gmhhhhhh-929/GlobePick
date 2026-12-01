import json
from pathlib import Path

import pytest

from agent_core.distribution import source_manifest, sync_vendor


def test_source_manifest_includes_editable_runtime_and_excludes_credentials(tmp_path):
    (tmp_path / 'src').mkdir()
    (tmp_path / 'src/a.py').write_text('value=1')
    (tmp_path / '.env').write_text('secret=never-deliver')
    before = source_manifest(tmp_path)
    assert '.env' not in before['files']
    (tmp_path / 'src/a.py').write_text('value=2')
    assert source_manifest(tmp_path)['sha256'] != before['sha256']


def test_sync_preserves_student_edits_and_rejects_simultaneous_changes(tmp_path):
    upstream, vendor = tmp_path / 'upstream', tmp_path / 'vendor'
    upstream.mkdir()
    (upstream / 'src').mkdir()
    (upstream / 'src/a.py').write_text('a=1')
    lock = tmp_path / 'agent-core.lock.json'
    sync_vendor(upstream, vendor, lock, apply=True)
    (vendor / 'src/a.py').write_text('a=student')
    assert sync_vendor(upstream, vendor, lock, apply=True)['conflicts'] == []
    assert (vendor / 'src/a.py').read_text() == 'a=student'
    (upstream / 'src/a.py').write_text('a=2')
    report = sync_vendor(upstream, vendor, lock, apply=True)
    assert report['conflicts'] == ['src/a.py']
    assert not report['applied']
    assert (vendor / 'src/a.py').read_text() == 'a=student'


def test_upstream_delete_does_not_delete_student_modification(tmp_path):
    upstream, vendor = tmp_path / 'u', tmp_path / 'v'
    upstream.mkdir()
    (upstream / 'a.py').write_text('base')
    lock = tmp_path / 'lock.json'
    sync_vendor(upstream, vendor, lock, apply=True)
    (vendor / 'a.py').write_text('student')
    (upstream / 'a.py').unlink()
    assert sync_vendor(upstream, vendor, lock, apply=True)['conflicts'] == ['a.py']
    assert (vendor / 'a.py').read_text() == 'student'


def test_manifest_rejects_symlink_sources(tmp_path):
    (tmp_path / 'x.py').symlink_to('/etc/passwd')
    with pytest.raises(ValueError, match='符号链接'):
        source_manifest(tmp_path)


def test_sync_failure_restores_original_tree(tmp_path, monkeypatch):
    upstream, vendor = tmp_path / 'u', tmp_path / 'v'
    upstream.mkdir()
    (upstream / 'a.py').write_text('base')
    lock = tmp_path / 'lock.json'
    sync_vendor(upstream, vendor, lock, apply=True)
    (upstream / 'a.py').write_text('new')
    rename = Path.rename
    def fail_stage(path, target):
        if path.name.startswith('.agent-core-sync-') and not path.name.endswith('-previous'):
            raise OSError('模拟文件系统替换失败')
        return rename(path, target)
    monkeypatch.setattr(Path, 'rename', fail_stage)
    with pytest.raises(OSError):
        sync_vendor(upstream, vendor, lock, apply=True)
    assert (vendor / 'a.py').read_text() == 'base'
