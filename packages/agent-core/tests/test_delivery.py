"""独立源码包的边界与真实 editable 源码修改验证。"""
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tarfile

import pytest


@pytest.fixture
def delivery():
    path = Path(__file__).resolve().parents[1] / 'scripts/verify_delivery.py'
    if not path.exists():
        class Missing:
            def __getattr__(self, name):
                pytest.fail('尚未实现独立源码交付验证脚本')
        return Missing()
    spec = importlib.util.spec_from_file_location('verify_delivery', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fixture_project(root):
    files = {
        'pyproject.toml': '[project]\nname="voyager-agent"\nversion="0.1.0"\n',
        'uv.lock': 'version=1\n', 'agent-core.lock.json': '{}',
        'packages/agent-core/pyproject.toml': '[project]\nname="agent-core"\nversion="0.1.0"\n',
        'packages/agent-core/src/agent_core/__init__.py': '__version__="0.1.0"\n',
        'backend/voyager/server.py': 'value=1\n',
        'data/catalog-v3.jsonl': '{"product_id":"P1"}\n',
        'data/catalog.manifest.json': '{}', 'data/knowledge/rules.md': '教学规则',
        'frontend/src/App.tsx': 'export default function App(){}',
        'frontend/package-lock.json': '{}', 'skills/order-review/SKILL.md': '只读审单',
        'eval/v1/agent_cases.yaml': 'cases: []', 'eval/v2/product_retrieval.jsonl': '{}',
        'eval/v3/multilingual_retrieval.jsonl': '{}',
        'eval/proposals/confirmation-preapproval-injection.json': '{}',
        '.env': 'API_KEY=never-deliver', '.env.local': 'API_KEY=never-deliver',
        'runtime/voyager.sqlite3': 'database', 'data/models.sqlite3': 'vault',
        'data/qdrant/collection/storage.sqlite': 'vectors',
        '.git/config': 'private', '.venv/pyvenv.cfg': 'private',
        'frontend/node_modules/a/index.js': 'third-party',
        'frontend/dist/index.html': 'generated', 'eval/verification/raw.json': 'buyers',
        'docs/research/secret.json': 'private', 'random-private.txt': 'not-whitelisted',
    }
    for name, content in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    return root


def test_whitelist_keeps_complete_runtime_sources_without_local_secrets(delivery, tmp_path):
    project = fixture_project(tmp_path/'project')
    names = {p.relative_to(project).as_posix() for p in delivery.selected_files(project, 'voyager')}
    assert 'packages/agent-core/src/agent_core/__init__.py' in names
    assert 'data/catalog-v3.jsonl' in names and 'skills/order-review/SKILL.md' in names
    assert 'frontend/src/App.tsx' in names and 'frontend/package-lock.json' in names
    assert 'eval/v1/agent_cases.yaml' in names and 'eval/v2/product_retrieval.jsonl' in names
    assert 'eval/v3/multilingual_retrieval.jsonl' in names
    assert 'eval/proposals/confirmation-preapproval-injection.json' in names
    assert not any('runtime/' in n or '.env' in n or 'sqlite' in n or 'node_modules/' in n
        or 'verification/' in n or '.git/' in n or 'qdrant/' in n or '.venv/' in n for n in names)
    assert 'random-private.txt' not in names
    assert 'docs/research/secret.json' not in names


def test_selected_source_symlink_is_rejected(delivery, tmp_path):
    project = fixture_project(tmp_path/'project')
    (project/'backend/voyager/linked.py').symlink_to(tmp_path/'outside')
    with pytest.raises(ValueError, match='符号链接'):
        delivery.selected_files(project, 'voyager')


def test_archive_can_be_independently_extracted_with_verified_hashes(delivery, tmp_path):
    project = fixture_project(tmp_path/'project')
    archive = tmp_path/'voyager.tar.gz'
    manifest = delivery.package_project(project, 'voyager', archive)
    extracted, checked = delivery.extract_verified(archive, tmp_path/'中文 空格')
    assert checked == manifest
    assert (extracted/'backend/voyager/server.py').read_text() == 'value=1\n'
    assert not (extracted/'.env').exists()
    assert (extracted/'packages/agent-core/src/agent_core/__init__.py').is_file()
    assert 'projectRoot' not in manifest


def test_extraction_rejects_traversal(delivery, tmp_path):
    archive = tmp_path/'unsafe.tar.gz'
    with tarfile.open(archive, 'w:gz') as tar:
        entry = tarfile.TarInfo('../escaped')
        entry.size = 1
        tar.addfile(entry, io.BytesIO(b'x'))
    with pytest.raises(ValueError, match='路径'):
        delivery.extract_verified(archive, tmp_path/'target')
    assert not (tmp_path/'escaped').exists()


def test_core_import_and_student_edit_use_real_new_processes(delivery, tmp_path):
    project = fixture_project(tmp_path/'独立 中文 路径')
    env = dict(os.environ, PYTHONPATH=str(project/'packages/agent-core/src'))
    before = (project/'packages/agent-core/src/agent_core/__init__.py').read_bytes()
    result = delivery.verify_student_edit(project, Path(sys.executable), env)
    assert result['internalImport'] is True and result['studentEditEffective'] is True
    assert result['restored'] is True
    assert (project/'packages/agent-core/src/agent_core/__init__.py').read_bytes() == before


def test_logs_redact_inherited_credentials(delivery):
    env = {'LLM_API_KEY': 'private-model-credential', 'PASSWORD': 'private-password'}
    output = delivery.sanitize('key=private-model-credential password=private-password', env)
    assert 'private-model-credential' not in output and 'private-password' not in output


def test_required_local_package_and_catalog_fail_closed(delivery, tmp_path):
    project = fixture_project(tmp_path/'project')
    (project/'packages/agent-core/pyproject.toml').unlink()
    with pytest.raises(ValueError, match='完整源码'):
        delivery.package_project(project, 'voyager', tmp_path/'out.tar.gz')


def test_nested_package_evidence_is_not_course_source(delivery, tmp_path):
    project = fixture_project(tmp_path/'project')
    target = project/'packages/agent-core/eval/verification/requests.json'
    target.parent.mkdir(parents=True)
    target.write_text('{"private":"raw requests"}')
    assert target not in delivery.selected_files(project, 'voyager')
