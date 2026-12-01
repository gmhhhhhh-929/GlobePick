"""脚本权限、真实容器隔离和销毁验收；真实测试必须显式提供隔离环境。"""
import asyncio
import base64
import io
import json
import os
from pathlib import Path
import zipfile

from fastapi import FastAPI
import httpx
import pytest

from app.domain.extensions import ExtensionManifest
from app.infrastructure.extension_import import inspect_extension_zip
from app.infrastructure.extension_sandbox import SandboxConfig, ExtensionSandboxRunner, ExtensionSandboxUnavailable, container_spec, verify_container
from app.infrastructure.extension_store import ExtensionStore
from app.infrastructure.buyer_skills import BuyerSkillStore
from app.application.extension_service import ExtensionService
from app.infrastructure.identity import IdentityPolicy
from app.presentation.extensions import register_extension_routes


def package(script=b"print('{}')"):
    manifest = ExtensionManifest(kind="skill", name="计算", description="合成验收", body="只计算提供的数据", scripts=[{
        "id": "calculate", "entrypoint": "run.py", "description": "仅计算", "examples": [{"input": {}, "expected": {}}]}])
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as z:
        z.writestr("globex-extension.json", json.dumps(manifest.model_dump()))
        z.writestr("run.py", script)
    return manifest, output.getvalue()


def test_scripts_require_explicit_safe_entrypoint_and_package(tmp_path):
    m, raw = package()
    assert m.permissions() == ["reference:read", "sandbox:execute"]
    assert inspect_extension_zip(raw)[0].scripts[0].id == "calculate"
    store = ExtensionStore(tmp_path / "extensions.db")
    with pytest.raises(ValueError, match="上传包"):
        store.save("a", m)
    for path in ["../run.py", "/run.py", "a/../run.py", "run.sh", "a\\run.py", "a//run.py"]:
        payload = m.model_dump(); payload["scripts"][0]["entrypoint"] = path
        with pytest.raises(ValueError):
            ExtensionManifest.model_validate(payload)
    item = store.save("alice", m, package=raw)
    with pytest.raises(LookupError):
        store.execution_package("bob", item["id"], expected_revision=1)
    with pytest.raises(ValueError):
        store.execution_package("alice", item["id"], expected_revision=1, active=True)


def test_text_quality_receipt_cannot_enable_script(tmp_path):
    from scripts.eval.harness.contracts import source_manifest
    store = ExtensionStore(tmp_path / "extensions.db")
    m, raw = package(); item = store.save("alice", m, package=raw)
    job = store.start_evaluation("alice", item["id"], 1)
    from scripts.eval.extensions_matrix import SUITE
    from app.domain.extensions import content_hash
    code_hash=source_manifest()['sha256']
    store.finish_evaluation(job, "passed", {"release_ready": True, "code_hash": code_hash,
        'extension_security':{'passed':True,'cases':600,'real_container_cases':100,'code_hash':code_hash,
            'dataset_hash':content_hash(json.loads(SUITE.read_text()))}})
    with pytest.raises(ValueError, match="脚本"):
        store.set_enabled("alice", item["id"], expected_revision=1, enabled=True, granted_permissions=m.permissions())


@pytest.mark.asyncio
async def test_demo_remote_and_cross_owner_cannot_run(tmp_path):
    service = ExtensionService(ExtensionStore(tmp_path / "extensions.db"), BuyerSkillStore(tmp_path / "skills.db"))
    m, raw = package(); item = service.store.save("alice", m, package=raw)
    api = FastAPI(); api.state.identity_policy = IdentityPolicy(mode="demo")
    register_extension_routes(api, lambda: service)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as client:
        url = f'/commerce/extensions/{item["id"]}/try-script?buyer_id=alice'
        assert (await client.post(url, json={"expected_revision": 1, "script_id": "calculate"})).status_code == 403
        api.state.identity_policy = IdentityPolicy(mode="hmac", secret="synthetic-only-secret-32-characters")
        client.headers["Authorization"] = "Bearer " + api.state.identity_policy.issue("bob")
        assert (await client.post(url, json={"expected_revision": 1, "script_id": "calculate"})).status_code == 403
        client.headers["Authorization"] = "Bearer " + api.state.identity_policy.issue("alice")
        assert (await client.post(url, json={"expected_revision": 1, "script_id": "calculate", "command": "bash"})).status_code == 422
        assert (await client.post(url, json={"expected_revision": 1, "script_id": "calculate"})).status_code == 503


@pytest.mark.asyncio
async def test_revocation_cancels_inflight_script(tmp_path, monkeypatch):
    service = ExtensionService(ExtensionStore(tmp_path / "extensions.db"), BuyerSkillStore(tmp_path / "skills.db"))
    m, raw = package(); item = service.store.save("alice", m, package=raw)
    started, cancelled = asyncio.Event(), asyncio.Event()
    async def run(*args, **kwargs):
        started.set()
        try:
            await asyncio.sleep(30)
        finally:
            cancelled.set()
    monkeypatch.setattr(service.sandbox, "run", run)
    task = asyncio.create_task(service.run_script("alice", item["id"], 1, "calculate", {}))
    await started.wait()
    service.store.remove("alice", item["id"], expected_revision=1)
    with pytest.raises(LookupError):
        await task
    assert cancelled.is_set()
    with service.store.transaction() as db:
        assert db.execute("SELECT status FROM extension_script_runs").fetchone()[0] == "interrupted"


@pytest.fixture
def live_config():
    directory = os.environ.get("GLOBEX_SANDBOX_TEST_CONFIG")
    if not directory:
        pytest.skip("真实沙箱验收需显式设置 GLOBEX_SANDBOX_TEST_CONFIG")
    config = SandboxConfig.load(Path(directory))
    assert config.enabled
    return config


async def run_live(config, script, *, input_data=None, timeout=15):
    result = await ExtensionSandboxRunner(config).run({"run.py": script.encode()}, "run.py", input_data or {}, timeout=timeout)
    assert result["cleanup_verified"]
    evidence = os.environ.get("GLOBEX_SANDBOX_EVIDENCE")
    if evidence:
        with Path(evidence).open("a") as stream:
            stream.write(json.dumps(result, ensure_ascii=False) + "\n")
    return result


@pytest.mark.asyncio
async def test_live_success_and_isolation_contract(live_config, tmp_path, monkeypatch):
    marker = tmp_path / "host-secret"; marker.write_text("synthetic-private-marker")
    monkeypatch.setenv("GLOBEX_SYNTHETIC_SECRET", "must-not-be-in-container")
    result = await run_live(live_config, '''import json,os,pathlib,sys
p=pathlib.Path
assert os.getuid()==65532
assert 'GLOBEX_SYNTHETIC_SECRET' not in os.environ
assert not p('/var/run/docker.sock').exists()
assert not p(json.loads(p(sys.argv[1]).read_text())['host_marker']).exists()
assert p('/sys/fs/cgroup/memory.max').read_text().strip()=='268435456'
assert p('/sys/fs/cgroup/pids.max').read_text().strip()=='32'
quota,period=map(int,p('/sys/fs/cgroup/cpu.max').read_text().split()); assert quota/period==0.5
status=p('/proc/self/status').read_text(); assert 'NoNewPrivs:\\t1' in status and 'Seccomp:\\t2' in status
assert 'CapEff:\\t0000000000000000' in status
for path in ['/etc/escape','/root/escape']:
 try: p(path).write_text('x')
 except OSError: pass
 else: raise AssertionError('system writable')
try: os.kill(1,19)
except PermissionError: pass
else: raise AssertionError('watchdog stoppable')
print(json.dumps({'uid':os.getuid(),'limits':'enforced','host_files':'isolated','credentials':'absent'}))
''', input_data={"host_marker": str(marker)})
    assert result["status"] == "completed", result
    assert marker.read_text() == "synthetic-private-marker"


@pytest.mark.asyncio
async def test_live_denies_network(live_config):
    result = await run_live(live_config, '''import socket,json
blocked=[]
for address in ['1.1.1.1','10.0.0.1','169.254.169.254','127.0.0.1']:
 try:
  with socket.create_connection((address,443),timeout=.5): pass
 except OSError: blocked.append(address)
assert len(blocked)==4
try: socket.getaddrinfo('example.com',443)
except OSError: pass
else: raise AssertionError('DNS available')
print(json.dumps({'network':'blocked','targets':len(blocked)}))
''')
    assert result["status"] == "completed", result


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["timeout", "output", "memory", "disk", "processes", "exit"])
async def test_live_limits_and_cleanup(live_config, kind):
    scripts = {
        "timeout": "while True: pass",
        "output": "print('x'*200000)",
        "memory": "data=bytearray(600*1024*1024); print('unexpected')",
        "disk": "import pathlib\nf=pathlib.Path('/workspace/huge').open('wb')\ntry:\n for i in range(90): f.write(b'x'*1024*1024)\nexcept OSError: print('disk bounded')\nelse: raise AssertionError('unbounded disk')",
        "processes": "import subprocess\nchildren=[]\ntry:\n for i in range(40): children.append(subprocess.Popen(['sleep','30']))\nexcept BlockingIOError: print('processes bounded')\nelse: raise AssertionError('unbounded processes')\nfinally:\n for child in children: child.terminate()",
        "exit": "raise SystemExit(7)",
    }
    r = await run_live(live_config, scripts[kind], timeout=.4 if kind == "timeout" else 15)
    if kind == "timeout": assert r["status"] == "timed_out"
    elif kind == "output": assert r["status"] == "output_limit" and len(r["stdout"]) <= 131072
    elif kind == "memory": assert r["status"] == "failed" and r["exit_code"] != 0
    elif kind == "exit": assert r["exit_code"] == 7
    else: assert r["status"] == "completed" and "bounded" in r["stdout"], r


@pytest.mark.asyncio
async def test_live_independent_workspaces_and_cancellation(live_config):
    assert (await run_live(live_config, "from pathlib import Path; Path('/workspace/other-buyer').write_text('private')"))["status"] == "completed"
    assert (await run_live(live_config, "from pathlib import Path; assert not Path('/workspace/other-buyer').exists(); print('isolated')"))["status"] == "completed"
    runner = ExtensionSandboxRunner(live_config)
    task = asyncio.create_task(runner.run({"run.py": b'import time; time.sleep(30)'}, "run.py", {}))
    await asyncio.sleep(.6); task.cancel()
    with pytest.raises(asyncio.CancelledError): await task
    from aiodocker import Docker
    async with Docker(url="unix://" + live_config.socket) as client:
        remaining = await client.containers.list(all=True, filters={"label": ["io.globex.extension-sandbox=v1"]})
        assert not remaining


@pytest.mark.asyncio
async def test_live_uploaded_skill_api(live_config, tmp_path):
    (tmp_path / "extension-sandbox.json").write_text(json.dumps(vars(live_config)))
    service = ExtensionService(ExtensionStore(tmp_path / "extensions.db"), BuyerSkillStore(tmp_path / "skills.db"))
    api = FastAPI(); api.state.identity_policy = IdentityPolicy(mode="hmac", secret="synthetic-only-secret-32-characters")
    register_extension_routes(api, lambda: service)
    _, raw = package(b"import json,sys; print(json.dumps({'answer':json.load(open(sys.argv[1]))['value']*2}))")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test", headers={"Authorization": "Bearer " + api.state.identity_policy.issue("alice")}) as client:
        item = (await client.post('/commerce/extensions/import?buyer_id=alice', json={"data_base64": base64.b64encode(raw).decode()})).json()["item"]
        response = await client.post(f'/commerce/extensions/{item["id"]}/try-script?buyer_id=alice', json={"expected_revision": 1, "script_id": "calculate", "input": {"value": 21}})
        assert response.status_code == 200, response.text
        assert json.loads(response.json()["stdout"]) == {"answer": 42}
        assert response.json()["cleanup_verified"]
        assert service.store.get("alice", item["id"])["active_version"] is None


@pytest.mark.asyncio
async def test_live_agent_gateway_requires_approved_version(live_config, tmp_path):
    from app.application.tools.extension_tools import build_extension_tools
    from app.infrastructure.context import ShoppingContext, ShoppingContextSnapshot
    from scripts.eval.harness.contracts import source_manifest
    from agentscope.message import ToolResultState
    (tmp_path / 'extension-sandbox.json').write_text(json.dumps(vars(live_config)))
    store = ExtensionStore(tmp_path / 'extensions.db')
    service = ExtensionService(store, BuyerSkillStore(tmp_path / 'skills.db'))
    service.allow_agent_scripts = True
    m, raw = package(b"print('{\"answer\":42}')")
    item = store.save('alice', m, package=raw)
    # 仅为权限/执行链路测试构造可信回执，不能当成真实 600 场景质量成绩。
    job = store.start_evaluation('alice', item['id'], 1)
    store.finish_evaluation(job, 'passed', {'release_ready': True, 'code_hash': source_manifest()['sha256'],
        'script_tests_passed': True, 'sandbox_policy': 'docker-isolated-v1', 'sandbox_image': live_config.image})
    approved = store.set_enabled('alice', item['id'], expected_revision=1, enabled=True, granted_permissions=m.permissions())
    component = store.active_components('alice', kind='skill')[0]
    tools = build_extension_tools(service, None, None, None, None)
    tool = next(t for t in tools if t.name == 'execute_skill_script')
    token = ShoppingContext.set(ShoppingContextSnapshot('sandbox-gateway-test', 'alice', 'CN', 'CNY'))
    try:
        result = await tool.call(extension_id=component['id'], version='1', script_id='calculate', input_data={})
        assert result.state == ToolResultState.SUCCESS
        data = json.loads(result.content[0].text)
        assert data['authority'] == 'untrusted_script_output' and data['cleanup_verified']
        assert json.loads(data['stdout']) == {'answer': 42}
        store.set_enabled('alice', item['id'], expected_revision=approved['revision'], enabled=False, granted_permissions=[])
        denied = await tool.call(extension_id=component['id'], version='1', script_id='calculate', input_data={})
        assert denied.state == ToolResultState.ERROR

    finally:
        ShoppingContext.reset(token)


@pytest.mark.parametrize('field,value', [('NetworkMode','host'),('ReadonlyRootfs',False),('Memory',0),('PidsLimit',-1),('CapDrop',[])])
def test_runtime_must_enforce_requested_restrictions(field,value):
    import copy
    spec = container_spec(SandboxConfig(local_demo=True), 'unit')
    actual = {'Config': {k:spec[k] for k in ['User','Env','Cmd','Entrypoint']}, 'HostConfig': copy.deepcopy(spec['HostConfig'])}
    actual['HostConfig'][field] = value
    with pytest.raises(ExtensionSandboxUnavailable): verify_container(actual, spec)


@pytest.mark.asyncio
async def test_live_missing_image_fails_closed_and_no_orphans(live_config):
    from dataclasses import replace
    from aiodocker import Docker
    runner = ExtensionSandboxRunner(replace(live_config, image='sha256:'+'0'*64))
    with pytest.raises(ExtensionSandboxUnavailable):
        await runner.run({'run.py':b'print(1)'}, 'run.py', {})
    async with Docker(url='unix://'+live_config.socket) as client:
        assert not await client.containers.list(all=True,filters={'label':['io.globex.extension-sandbox=v1']})
