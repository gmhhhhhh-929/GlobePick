"""真实模型验收：只用新建临时账号、独立目录和演示商品，不批准扩展发布。"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import tempfile
import time

from app.domain.extensions import ExtensionManifest, AgentOptions
from app.infrastructure.eventbus import observe_run_events


async def run(output):
    if output.exists():
        raise ValueError('请使用新的证据文件')
    output.parent.mkdir(parents=True,exist_ok=True)
    record={'execution':'real_model_native_agent','release_approved':False,'runs':[]}
    with tempfile.TemporaryDirectory(prefix='globex-native-agent-') as temporary:
        os.environ.update(DATA_DIR=temporary,DATABASE_URL='sqlite+aiosqlite:///'+temporary+'/globex.db',PROMPT_PIN_VERSION='',REDIS_URL='',QUEUE_ENABLED='0',
            AUTOMATION_WORKER_MODE='off',LLM_MODEL='qwen3.8-flash',LLM_FALLBACK_MODEL='',
            EMBEDDING_BASE_URL='http://127.0.0.1:9',EMBEDDING_API_KEY='synthetic-unavailable',OTLP_ENDPOINT='')
        from app.composition import build_container
        container=await build_container()
        service=container.orchestrator._sessions._main_factory.extension_service
        try:
            items=[]
            for mode in ('fresh','fork'):
                events=[];start=time.monotonic()
                manifest=ExtensionManifest(kind='agent',name='合成验收角色-'+mode,description='仅验证真实模型和商品工具链路',
                    body='先查询商品，引用工具返回的商品编号和价格。没有结果就明确说明。不能下单。',
                    tools=['product_search_tool'],agent=AgentOptions(context=mode,max_turns=4))
                item=service.store.save('synthetic-native-agent',manifest)
                items.append(item)
                row={'mode':mode,'status':'failed'}
                try:
                    with observe_run_events(events.append):
                        result=await service.trial_runner.try_draft('synthetic-native-agent',item['id'],1,'main',
                            '请使用查询商品工具查询 P1003 双肩包，收货地中国，只列出实际查询到的商品编号和商品价。不下单。')
                    row.update(status='completed',result=result,events=[e.to_dict() for e in events if e.type!='token.delta'])
                    row['passed']=any(e.type=='tool.invoke' for e in events) and 'P1003' in result['result'] and service.store.get('synthetic-native-agent',item['id'])['active_version'] is None
                except Exception as exc:
                    row.update(error_type=type(exc).__name__,reason=str(exc)[:200],passed=False)
                row['elapsed_ms']=round((time.monotonic()-start)*1000);record['runs'].append(row)
                output.write_text(json.dumps(record,ensure_ascii=False,indent=2))
            # 仅独立临时数据库的授权夹具；验证执行器，不作为扩展发布证据。
            from app.application.tools.extension_tools import build_extension_tools
            from app.infrastructure.context import ShoppingContext,ShoppingContextSnapshot
            from app.infrastructure.budget import init_budget
            from agentscope.state import AgentState
            from agentscope.message import UserMsg
            with service.store.transaction() as db:
                for item in items:
                    db.execute('UPDATE extension_heads SET active_version=version,grants=? WHERE buyer=? AND id=?',
                        (json.dumps(item['permissions']),'synthetic-native-agent',item['id']))
            active=service.store.active_components('synthetic-native-agent')
            scope=ShoppingContext.set(ShoppingContextSnapshot('synthetic-team','synthetic-native-agent','zh-CN','CNY'))
            try:
                snapshot=await service.model_registry.resolve_default(buyer_id='synthetic-native-agent')
                ShoppingContext.set_model(snapshot,await service.model_registry.runtime_for_snapshot(snapshot,'synthetic-native-agent'))
                init_budget(60000)
                runner=service.trial_runner
                tools=build_extension_tools(service,runner.search_factory,runner.settings,runner.bus,runner.throttle,runner.throttle_factory,
                    state_provider=lambda:AgentState(context=[UserMsg('buyer','比较 P1003 双肩包；只查询，不下单。')]))
                team=next(t for t in tools if t.name=='invoke_extension_team')
                tasks=[{'key':str(i),'extension_id':c['id'],'version':c['version'],'demands':'查询 P1003 双肩包的商品价，仅提供查到的证据。'} for i,c in enumerate(active)]
                tasks.append({'key':'summary','extension_id':active[0]['id'],'version':active[0]['version'],
                    'demands':'根据前置查询结果简要归纳共同结论。不下单。','depends_on':['0','1']})
                chunk=await team.call(tasks=tasks)
                result=json.loads(chunk.content[0].text)
                record['team']={'authorization':'isolated_test_fixture_not_release','result':result,
                    'passed':len(result.get('tasks',[]))==3 and all('error' not in r and 'P1003' in r.get('result','') for r in result.get('tasks',[]))}
            finally:
                ShoppingContext.reset(scope)
            record['passed']=all(r['passed'] for r in record['runs']) and record['team']['passed']
        finally:
            await service.close()
            await container.shutdown()
            output.write_text(json.dumps(record,ensure_ascii=False,indent=2))
    print(json.dumps({'passed':record.get('passed',False),'runs':[{'mode':r['mode'],'passed':r['passed'],'elapsed_ms':r['elapsed_ms'],'error_type':r.get('error_type')} for r in record['runs']]},ensure_ascii=False))
    return record.get('passed',False)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    raise SystemExit(0 if asyncio.run(run(args.output)) else 1)
