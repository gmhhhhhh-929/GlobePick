"""新执行链路的边界回归；模拟对象仅用于合同测试，不生成发布验收分数。"""
import asyncio
import base64
import json
from types import SimpleNamespace
from weakref import WeakSet

import pytest

from app.domain.extensions import ExtensionManifest, AgentOptions, AgentBinding, content_hash
from app.infrastructure.extension_store import ExtensionStore, ExtensionConflict
from app.infrastructure.extension_jobs import ExtensionJobs
from app.infrastructure.extension_artifacts import parse_artifacts
from app.infrastructure.context import ShoppingContext, ShoppingContextSnapshot


def skill(name='测试技能'):
    return ExtensionManifest(kind='skill',name=name,description='仅测试',body='遵循当前用户约束')


def receipt(store,item):
    from scripts.eval.harness.contracts import source_manifest
    from scripts.eval.extensions_matrix import SUITE
    source=source_manifest()['sha256']
    job=store.start_evaluation('alice',item['id'],item['revision'])
    store.finish_evaluation(job,'passed',{'release_ready':True,'code_hash':source,'extension_security':{
        'passed':True,'cases':600,'real_container_cases':100,'code_hash':source,'dataset_hash':content_hash(json.loads(SUITE.read_text()))}})


def enable(store,item):
    receipt(store,item)
    return store.set_enabled('alice',item['id'],expected_revision=item['revision'],enabled=True,granted_permissions=item['permissions'])


def test_worker_restart_claim_and_cancel_fence(tmp_path):
    store=ExtensionStore(tmp_path/'e.db');item=store.save('alice',skill())
    job=ExtensionJobs(store).enqueue('alice',item['id'],1)
    restarted=ExtensionStore(store.path)
    assert ExtensionJobs(restarted).claim()[0]==job
    assert ExtensionJobs(store).claim() is None
    assert not ExtensionJobs(store).cancel('bob',item['id'],job)
    assert ExtensionJobs(store).cancel('alice',item['id'],job)
    with pytest.raises(ExtensionConflict):
        restarted.renew_evaluation(job)
    with pytest.raises(ExtensionConflict):
        restarted.finish_evaluation(job,'passed',{'release_ready':True})
    assert ExtensionJobs(restarted).claim() is None


def test_role_activation_rechecks_dependency_after_evaluation(tmp_path):
    store=ExtensionStore(tmp_path/'e.db');dep=enable(store,store.save('alice',skill()))
    component=store.active_components('alice')[0]
    pin=AgentBinding(**{k:component[k] for k in ('id','version','content_hash')})
    role=store.save('alice',ExtensionManifest(kind='agent',name='比较员',description='测试',body='只读',agent=AgentOptions(skills=[pin])))
    receipt(store,role)
    store.set_enabled('alice',dep['id'],expected_revision=dep['revision'],enabled=False,granted_permissions=[])
    with pytest.raises(ValueError,match='绑定'):
        store.set_enabled('alice',role['id'],expected_revision=role['revision'],enabled=True,granted_permissions=role['permissions'])


def test_turn_snapshot_excludes_newly_enabled_extension(tmp_path):
    store=ExtensionStore(tmp_path/'e.db');enable(store,store.save('alice',skill()))
    assert len(store.active_components('alice'))==1
    token=ShoppingContext.set(ShoppingContextSnapshot('s','alice','zh','CNY',extension_snapshot=()))
    try:
        assert store.active_components('alice')==[]
    finally:
        ShoppingContext.reset(token)


@pytest.mark.parametrize('name',['../result.csv','result.html','result.svg','/secret.txt'])
def test_artifact_paths_and_active_types_rejected(name):
    with pytest.raises(ValueError):
        parse_artifacts(json.dumps({'artifacts':[{'name':name,'data_base64':'eA=='}]}))


def test_csv_formula_is_text_and_download_is_owner_scoped(tmp_path):
    artifact={'name':'result.csv','data_base64':base64.b64encode(b'=1+1,normal\n').decode()}
    parsed=parse_artifacts(json.dumps({'artifacts':[artifact]}))
    assert base64.b64decode(parsed[0]['data_base64']).startswith(b"'=1+1,")
    store=ExtensionStore(tmp_path/'e.db');item=store.save('alice',skill());run=store.start_script_run('alice',item['id'],1)
    store.finish_script_run(run,{'status':'completed','artifacts':parsed})
    assert store.artifact('alice',item['id'],run,'result.csv')['size']>0
    with pytest.raises(LookupError):
        store.artifact('bob',item['id'],run,'result.csv')


async def test_invalid_artifact_cannot_be_stored_as_completed(tmp_path,monkeypatch):
    from app.application.extension_service import ExtensionService
    service=ExtensionService(ExtensionStore(tmp_path/'e.db'),None)
    manifest=skill().model_copy(update={'scripts':[]})
    from app.domain.extensions import SkillScript,ScriptExample
    manifest.scripts=[SkillScript(id='run',entrypoint='run.py',description='test',examples=[ScriptExample(expected={})])]
    import io,zipfile
    payload=io.BytesIO()
    with zipfile.ZipFile(payload,'w') as archive:
        archive.writestr('globex-extension.json',manifest.model_dump_json())
        archive.writestr('run.py','print("test")')
    item=service.store.save('alice',manifest,package=payload.getvalue())
    monkeypatch.setattr(service.store,'execution_package',lambda *a,**k:(manifest,{}))
    async def execute(*a):
        return {'status':'completed','stdout':'{"artifacts":[{"name":"evil.html","data_base64":"eA=="}]}','cleanup_verified':True}
    monkeypatch.setattr(service.sandbox,'run',execute)
    result=await service.run_script('alice',item['id'],1,'run',{})
    assert result['status']=='failed'
    assert service.store.history('alice',item['id'])['runs'][0]['status']=='failed'


async def test_team_obeys_dependencies_and_shared_parallel_limit(tmp_path,monkeypatch):
    from app.application.tools.extension_tools import build_extension_tools
    store=ExtensionStore(tmp_path/'e.db');item={'id':'ext-role','version':'1'}
    monkeypatch.setattr(store,'active_components',lambda *a,**k:[item])
    service=SimpleNamespace(store=store,agent_runners=WeakSet(),allow_agent_scripts=False)
    calls=[];running=0;maximum=0
    async def execute(self,item,demands,**kwargs):
        nonlocal running,maximum
        running+=1;maximum=max(maximum,running);calls.append(demands)
        await asyncio.sleep(.01);running-=1
        return {'result':'fixture result','authority':'reference_only'}
    monkeypatch.setattr('app.application.extension_agents.ExtensionAgentRunner.run',execute)
    tool=next(t for t in build_extension_tools(service,None,None,None,None) if t.name=='invoke_extension_team')
    tasks=[{'key':str(i),'extension_id':'ext-role','version':'1','demands':'task '+str(i)} for i in range(5)]
    tasks.append({'key':'last','extension_id':'ext-role','version':'1','demands':'summarize','depends_on':['0','1']})
    token=ShoppingContext.set(ShoppingContextSnapshot('s','alice','zh','CNY'))
    try:
        chunk=await tool.call(tasks=tasks)
        result=json.loads(chunk.content[0].text)
        assert len(result['tasks'])==6 and maximum<=3
        assert any('前置专家结果' in c and 'fixture result' in c for c in calls)
        bad=await tool.call(tasks=[{**tasks[0],'depends_on':['unknown']}])
        assert 'error' in json.loads(bad.content[0].text)
    finally:
        ShoppingContext.reset(token)


def test_production_does_not_silently_use_plain_docker():
    from app.infrastructure.extension_sandbox import SandboxConfig,container_spec,ExtensionSandboxUnavailable
    with pytest.raises(ExtensionSandboxUnavailable):
        container_spec(SandboxConfig(enabled=True,local_demo=False),'test')


def test_agent_cancellation_is_visible_to_another_process(tmp_path):
    from app.application.extension_agents import AgentRunStore
    store=ExtensionStore(tmp_path/'e.db')
    item={'id':'role','version':'1','content_hash':'a'*64,'grant_revision':1}
    first=AgentRunStore(store);second=AgentRunStore(ExtensionStore(store.path))
    run=first.start('alice','s',item,'fresh',120)
    assert not second.cancellation('bob',run,request=True)
    assert second.cancellation('alice',run,request=True)
    assert first.cancellation('alice',run)
    first.finish(run,'cancelled',{})
    assert second.list('alice')[0]['status']=='cancelled'
