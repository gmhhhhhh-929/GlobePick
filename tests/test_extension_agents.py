"""角色权限、fork 历史与并行配额契约；不伪造模型质量分数。"""
import asyncio
from types import SimpleNamespace

import pytest
from agentscope.message import AssistantMsg, TextBlock, ToolCallBlock, ToolCallState, UserMsg
from agentscope.state import AgentState

from app.application.extension_agents import fork_state, AgentRunStore, ExtensionAgentRunner
from app.domain.extensions import ExtensionManifest, AgentOptions
from app.infrastructure.context import ShoppingContext, ShoppingContextSnapshot
from app.infrastructure.extension_store import ExtensionStore


def role():
    manifest = ExtensionManifest(kind='agent',name='expert',description='test',body='只读分析',tools=['product_search_tool']).model_dump()
    return {'id':'ext-test-role','parent_id':'ext-test','version':'1','content_hash':'a'*64,'grant_revision':1,'manifest':manifest}


def test_fork_is_independent_and_omits_pending_dispatch():
    parent = AgentState(context=[UserMsg('buyer','预算 500'),AssistantMsg('main',[TextBlock(type='text',text='先查询商品')]),
        AssistantMsg('main',[ToolCallBlock(type='tool_call',id='pending',name='invoke_extension_agent',input='{}',state=ToolCallState.SUBMITTED)])],
        middle_context={'private':'do not copy'},summary='已完成摘要')
    before = parent.model_dump_json()
    child = fork_state(parent)
    assert len(child.context)==2 and child.summary=='已完成摘要'
    assert child.session_id!=parent.session_id and child.middle_context=={}
    child.context[0].content = 'changed'
    assert parent.model_dump_json()==before


def test_run_quota_and_owner_scope(tmp_path):
    runs=AgentRunStore(ExtensionStore(tmp_path/'extensions.db'));item=role()
    ids=[runs.start('alice','session',item,'fresh',120) for _ in range(3)]
    with pytest.raises(ValueError,match='3'):
        runs.start('alice','other-session',item,'fork',120)
    assert runs.list('bob')==[]
    runs.finish(ids[0],'completed',{'result':'ok'})
    runs.start('alice','session',item,'fork',120)
    with runs.store.transaction() as db:
        db.execute("UPDATE extension_agent_runs SET expires=0 WHERE status='running'")
    assert sum(r['status']=='interrupted' for r in runs.list('alice'))==3


@pytest.mark.parametrize('options',[{'max_turns':9},{'timeout_seconds':181},{'context':'all_permissions'},{'shell':'bash'}])
def test_role_config_cannot_expand_execution(options):
    with pytest.raises(ValueError):
        AgentOptions(**options)


async def test_revoked_role_stops_before_model_call(tmp_path):
    item=role();service=SimpleNamespace(store=ExtensionStore(tmp_path/'ext.db'))
    runner=ExtensionAgentRunner(service,None,None,None,None)
    token=ShoppingContext.set(ShoppingContextSnapshot('session','alice','zh','CNY'))
    try:
        with pytest.raises(ValueError,match='撤销'):
            await runner.run(item,'帮我比较')
        assert runner.runs.list('alice')==[]
    finally:
        ShoppingContext.reset(token)


async def test_agent_receives_only_allowed_tools_and_closes_model(tmp_path,monkeypatch):
    item=role();store=ExtensionStore(tmp_path/'ext.db')
    monkeypatch.setattr(store,'active_components',lambda buyer: [item])
    service=SimpleNamespace(store=store,model_registry=None)
    created=[];closed=[]
    class Worker:
        def __init__(self,**kwargs):
            self.state=kwargs['state'];created.append(kwargs)
        async def reply(self,message):
            return AssistantMsg('extension_expert','有依据的结论')
    async def close(worker):
        closed.append(worker)
    from agentscope.tool import FunctionTool
    def product_search_tool(query: str):
        return query
    def create_order_tool(query: str):
        return query
    factory=SimpleNamespace(build_tools=lambda **kwargs: [FunctionTool(product_search_tool),FunctionTool(create_order_tool)])
    monkeypatch.setattr('app.application.extension_agents.Agent',Worker)
    monkeypatch.setattr('app.application.extension_agents.create_chat_model',lambda *a,**k: object())
    monkeypatch.setattr('app.application.agents.model_selection.close_agent_model',close)
    from app.infrastructure.eventbus import TradeEventBus
    runner=ExtensionAgentRunner(service,factory,None,TradeEventBus(),None)
    token=ShoppingContext.set(ShoppingContextSnapshot('session','alice','zh','CNY'))
    try:
        result=await runner.run(item,'比较材质')
        assert result['authority']=='reference_only' and result['result']=='有依据的结论'
        assert closed and runner.runs.list('alice')[0]['status']=='completed'
        schemas=await created[0]['toolkit'].get_tool_schemas()
        assert [s['function']['name'] for s in schemas]==['product_search_tool']
    finally:
        ShoppingContext.reset(token)
