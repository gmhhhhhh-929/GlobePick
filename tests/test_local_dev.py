"""独立启动器的配置边界和进程清理，不连接真实模型或业务库。"""
from pathlib import Path
import subprocess

import pytest

from scripts import dev, local_dev


def test_entry_dispatch_preserves_explicit_workspace(monkeypatch):
    from scripts import workspace_dev
    calls = []
    monkeypatch.setattr(workspace_dev, 'main', lambda args: calls.append(('workspace', args)) or 0)
    monkeypatch.setattr(local_dev, 'main', lambda args: calls.append(('local', args)) or 0)
    assert dev.main(['--workspace', 'check']) == 0
    assert dev.main(['check']) == 0
    assert calls == [('workspace', ['check']), ('local', ['check'])]


def test_missing_configuration_is_actionable_and_does_not_echo_values(monkeypatch, tmp_path):
    monkeypatch.setattr(local_dev.importlib.util, 'find_spec', lambda name: None)
    errors = local_dev.preflight(tmp_path, {'LLM_API_KEY': 'private-value'}, external=True)
    assert any('commerce' in error and 'uv sync' in error for error in errors)
    assert any('COMMERCE_SERVICE_URL' in error for error in errors)
    assert any('LLM_BASE_URL' in error for error in errors)
    assert 'private-value' not in '\n'.join(errors)


def test_local_environment_isolates_storage_and_keeps_model_configuration(monkeypatch, tmp_path):
    from scripts import bootstrap_local
    data = tmp_path / 'isolated'
    monkeypatch.setattr(bootstrap_local, 'load_environment', lambda *a, **kw: {'DATA_DIR': str(data), 'COMMERCE_BUYER_TOKEN': 'new-local'})
    monkeypatch.setenv('DATABASE_URL', 'sqlite:///production.sqlite')
    monkeypatch.setenv('AGENT_SHARED_CATALOG_URL', 'http://old-host')
    monkeypatch.setenv('REDIS_URL', 'redis://old-host')
    monkeypatch.setenv('PROMPT_PIN_VERSION', 'old-pin')
    monkeypatch.setenv('LLM_API_KEY', 'test-model-key')
    env = local_dev.environment(tmp_path)
    assert env['DATABASE_URL'] == 'sqlite+aiosqlite:///' + (data / 'globex.db').as_posix()
    assert env['AGENT_SHARED_CATALOG_URL'] == env['REDIS_URL'] == env['PROMPT_PIN_VERSION'] == ''
    assert env['LLM_API_KEY'] == 'test-model-key'


def test_external_mode_does_not_initialize_or_replace_central_connection(monkeypatch, tmp_path):
    monkeypatch.setenv('COMMERCE_SERVICE_URL', 'https://central.example.test')
    monkeypatch.setenv('COMMERCE_BUYER_TOKEN', 'test-gateway')
    env = local_dev.environment(tmp_path, external=True)
    assert env['COMMERCE_SERVICE_URL'] == 'https://central.example.test'
    assert env['COMMERCE_BUYER_TOKEN'] == 'test-gateway'
    specs = local_dev.service_specs(env, external=True, port=8000, commerce_port=8003, knowledge_port=8004)
    assert [s[0] for s in specs] == ['globex']
    assert not (tmp_path / 'runtime').exists()


def test_busy_port_is_not_adopted():
    import socket
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        with pytest.raises(RuntimeError, match='不会接管'):
            local_dev.check_ports([('commerce', listener.getsockname()[1], '/v1/health', [])])


def test_failed_start_cleans_up_only_spawned_children(monkeypatch, tmp_path):
    class Child:
        terminated = False
        def poll(self): return 1 if self.terminated else None
        def terminate(self): self.terminated = True
        def send_signal(self, _): self.terminated = True
        def wait(self, **kwargs): return 0
    child = Child()
    monkeypatch.setattr(local_dev, 'check_ports', lambda specs: None)
    monkeypatch.setattr(local_dev, 'healthy', lambda *args: False)
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **kw: child)
    with pytest.raises(RuntimeError, match='启动超时'):
        local_dev.run_services(tmp_path, {}, [('commerce', 8003, '/v1/health', [])], tmp_path / 'logs', -.1)
    assert child.terminated


def test_status_does_not_require_model_key_or_initialization(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(local_dev, 'healthy', lambda *args: True)
    monkeypatch.setattr(local_dev, 'environment', lambda *a, **kw: pytest.fail('status 不应读取凭据'))
    assert local_dev.main(['status'], project=tmp_path) == 0
    assert 'globex: 在线' in capsys.readouterr().out


def test_langfuse_variable_references_are_preserved_for_validation(monkeypatch, tmp_path):
    for name in ('LANGFUSE_PUBLIC_KEY', 'LANGFUSE_SECRET_KEY'):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / '.env').write_text('LLM_API_KEY=test-only\nLANGFUSE_SECRET_KEY=${LLM_API_KEY}\n', encoding='utf-8')
    assert local_dev.environment(tmp_path, external=True)['LANGFUSE_SECRET_KEY'] == '${LLM_API_KEY}'


def test_each_service_only_receives_its_gateway_role():
    from scripts.bootstrap_local import TOKEN_NAMES
    env = {name: name for name in TOKEN_NAMES}
    env.update(LLM_API_KEY='test-only', KNOWLEDGE_MODEL_API_KEY='test-knowledge')
    buyer = local_dev.child_environment(env, 'globex')
    assert set(buyer).intersection(TOKEN_NAMES) == {'COMMERCE_BUYER_TOKEN', 'KNOWLEDGE_BUYER_TOKEN'}
    assert buyer['LLM_API_KEY'] == 'test-only'
    central = local_dev.child_environment(env, 'commerce')
    assert set(central).intersection(TOKEN_NAMES) == {'COMMERCE_BUYER_TOKEN', 'COMMERCE_MERCHANT_TOKEN'}
    assert 'LLM_API_KEY' not in central
