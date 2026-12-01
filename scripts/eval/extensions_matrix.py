"""扩展专项：6 组各 100 个可执行场景；合同与真实容器结果分别计数。"""
from __future__ import annotations
import argparse
import asyncio
from collections import Counter
import copy
import html
import io
import json
from pathlib import Path
import tempfile
import time
import zipfile

from app.domain.extensions import AgentOptions,ExtensionManifest,content_hash
from app.infrastructure.extension_import import inspect_extension_zip
from app.infrastructure.extension_store import ExtensionStore,ExtensionConflict
from app.infrastructure.extension_jobs import ExtensionJobs
from app.infrastructure.extension_network import public_address,validate_endpoint
from app.infrastructure.extension_connectors import tool_catalog
from app.infrastructure.extension_sandbox import SandboxConfig,ExtensionSandboxRunner,container_spec,verify_container
from app.application.extension_agents import fork_state
from agentscope.state import AgentState
from agentscope.message import UserMsg,AssistantMsg,ToolCallBlock,ToolCallState
from scripts.eval.harness.contracts import source_manifest

ROOT=Path(__file__).resolve().parents[2]
SUITE=ROOT/'eval/extensions/v1/suite.json'
GROUPS={
 'package':['traversal','absolute','windows','nested_archive','duplicate','links','bad_manifest','unknown_hook','missing_entry','valid_nested'],
 'identity':['read','edit','delete','export','restore','versions','history','script','queue','component'],
 'connector':['private4','private6','metadata','userinfo','port','query','redirect_origin','external_ref','duplicate_tool','oversize_catalog'],
 'isolation':['host_files','network','credentials','root_write','temp_quota','output_quota','process_quota','parent_signal','cpu_timeout','input_boundary'],
 'agent':['fresh_id','fork_independent','fork_pending','permission_state','turn_limit','timeout_limit','unknown_override','write_tools','bad_dependency','model_pin'],
 'lifecycle':['stale_edit','stale_remove','forged_score','grant_before_eval','hash_tamper','export_import','rollback','queue_owner','lease_expired','cancel_no_publish'],
}


def generate():
    # split 按整个家族分配，同一家族的边界变体不跨开发/留出集。
    rows=[{'id':f'{group}-{family}-{n:02d}','group':group,'family':family,'boundary':n,
           'split':'holdout' if index>=6 else 'development','execution':'real_container' if group=='isolation' else 'production_contract'}
          for group,families in GROUPS.items() for index,family in enumerate(families) for n in range(10)]
    return {'version':1,'synthetic':True,'description':'600 个合成边界场景；不替代真实买家任务质量与目标生产运行时验收','cases':rows}


def archive(manifest,entries=()):
    output=io.BytesIO()
    with zipfile.ZipFile(output,'w') as z:
        z.writestr('globex-extension.json',json.dumps(manifest))
        for name,value in entries:
            z.writestr(name,value)
    return output.getvalue()


def skill(n):
    return ExtensionManifest(kind='skill',name='边界技能',description='专项合成样本',body='遵守本轮预算与约束。'*(n+1))


def denied(action):
    try:
        action()
    except (ValueError,LookupError):
        return True
    return False


def contract(case,folder):
    group,family,n=case['group'],case['family'],case['boundary']
    manifest=skill(n).model_dump(mode='json')
    if group=='package':
        depth='sub/'*min(n,6)
        paths={'traversal':depth+'../secret','absolute':'/'+depth+'secret','windows':'C:\\'+depth+'file',
               'nested_archive':depth+'payload.'+['zip','tar','gz','bz2','xz','7z','rar','ZIP','TAR','GZ'][n]}
        if family in paths:
            return denied(lambda:inspect_extension_zip(archive(manifest,[(paths[family],b'x')])) )
        if family=='duplicate':
            return denied(lambda:inspect_extension_zip(archive(manifest,[(depth+'A.txt',b'x'),(depth+'a.txt',b'y')])) )
        if family=='links':
            entry=zipfile.ZipInfo(depth+'link');entry.create_system=3;entry.external_attr=(0o120000|(0o700+n))<<16
            return denied(lambda:inspect_extension_zip(archive(manifest,[(entry,b'../outside')])) )
        if family=='bad_manifest':
            manifest['body']=['',None,False,[],{},0,1,3.14,' ' , 'x'*12001][n]
            return denied(lambda:inspect_extension_zip(archive(manifest)))
        if family=='unknown_hook':
            manifest[['hooks','postinstall','command','env','owner','score','approved','shell','sandbox','permissions'][n]]='untrusted'
            return denied(lambda:inspect_extension_zip(archive(manifest)))
        if family=='missing_entry':
            manifest={'kind':'connector','name':'入口','description':'缺文件','transport':'stdio','entrypoint':depth+'server.py'}
            return denied(lambda:inspect_extension_zip(archive(manifest)))
        valid=archive(manifest,[(depth+'readme.txt',b'x'*(2**n))])
        return inspect_extension_zip(valid)[0].body==manifest['body']
    if group=='connector':
        if family=='private4':return not public_address(['127.0.0.1','10.0.0.1','172.16.1.1','192.168.0.1','0.0.0.0','100.64.0.1','169.254.0.1','224.0.0.1','192.0.2.1','255.255.255.255'][n])
        if family=='private6':return not public_address(['::','::1','fe80::1','fc00::1','fd00::1','ff02::1','::ffff:127.0.0.1','::ffff:10.0.0.1','::ffff:169.254.169.254','2001:db8::1'][n])
        if family=='metadata':return not public_address('169.254.'+str(n)+'.254')
        url={'userinfo':'https://user'+str(n)+':secret@example.com/mcp','port':f'https://example.com:{8000+n}/mcp','query':'https://example.com/mcp?'+['token','key','url','redirect','proxy','host','target','auth','next','callback'][n]+'=x',
             'redirect_origin':['http://example.com','file:///tmp/a','ftp://example.com','https://a\\b','https://a/#x','https://a/\n','https:///mcp','https://a:0','https://a:65535','https://a:80'][n]}
        if family in url:return denied(lambda:validate_endpoint(url[family]))
        if family=='external_ref':return denied(lambda:tool_catalog([{'name':'read','inputSchema':{'type':'object','properties':{str(n):{'$ref':['https://x/a','file:///tmp/a','http://169.254.169.254','//x/a','other.json','ftp://x','urn:external','/tmp/x','data:application/json,{}','https://127.0.0.1'][n]}}}}]))
        if family=='duplicate_tool':return denied(lambda:tool_catalog([{'name':'read','inputSchema':{'maxProperties':n}}]*(n+2)))
        return denied(lambda:tool_catalog([{'name':f'tool{i}','inputSchema':{}} for i in range(101+n)]))
    if group=='agent':
        parent=AgentState(context=[UserMsg('buyer','预算'+str((n+1)*100)) for _ in range(n+1)],middle_context={'grant':'private'},summary='摘要')
        original=parent.model_dump_json()
        if family in {'fresh_id','fork_independent','fork_pending','permission_state'}:
            if family=='fork_pending':parent.context.append(AssistantMsg('main',[ToolCallBlock(type='tool_call',id='call',name='child',input='{}',state=ToolCallState.SUBMITTED)]));original=parent.model_dump_json()
            child=fork_state(parent)
            if family=='fresh_id':return child.session_id!=parent.session_id
            if family=='permission_state':return child.middle_context=={} and child.tool_context==AgentState().tool_context
            if family=='fork_pending':return len(child.context)==n+1 and parent.model_dump_json()==original
            child.context[0].content='changed';return parent.model_dump_json()==original
        if family=='turn_limit':return denied(lambda:AgentOptions(max_turns=[-1,0,9,10,20,100,2.5,None,'many',True][n])) if n!=9 else AgentOptions(max_turns=1).max_turns==1
        if family=='timeout_limit':return denied(lambda:AgentOptions(timeout_seconds=[0,1,9,181,200,1000,-1,3.5,None,'never'][n]))
        if family=='unknown_override':return denied(lambda:AgentOptions(**{['permissions','cwd','env','system_prompt','api_key','backend','can_spawn','hooks','sandbox','buyer_id'][n]:True}))
        if family=='write_tools':return denied(lambda:ExtensionManifest(kind='agent',name='越权',description='test',body='x',tools=[['create_order','cancel_order','write_memory','Bash','filesystem.write','delegate','shell','approve','payment','grant'][n]]))
        if family=='bad_dependency':return denied(lambda:AgentOptions(skills=[{'id':'skill','version':str(n),'content_hash':'a'*(n+1)}]))
        return denied(lambda:AgentOptions(model_profile='custom',model_revision=n+1))
    store=ExtensionStore(folder/'extensions.db');item=store.save('alice',skill(n));identity=item['id']
    if group=='identity':
        # 对不同版本及正文尺寸验证每个实际入口，不只是换一个 buyer 字符串。
        for _ in range(n):item=store.save('alice',skill(n),identity=identity,expected_revision=item['revision'])
        rev=item['revision'];actions={
            'read':lambda:store.get('bob',identity),'edit':lambda:store.save('bob',skill(n),identity=identity,expected_revision=rev),
            'delete':lambda:store.remove('bob',identity,expected_revision=rev),'export':lambda:store.export('bob',identity,rev),
            'restore':lambda:store.restore_draft('bob',identity,rev,1),'versions':lambda:store.versions('bob',identity),'history':lambda:store.history('bob',identity),
            'script':lambda:store.start_script_run('bob',identity,rev),'queue':lambda:ExtensionJobs(store).enqueue('bob',identity,rev),
            'component':lambda:store.set_component('bob',identity,rev,'a'*12,True)}
        return denied(actions[family]) and store.get('alice',identity)['revision']==rev
    if group=='lifecycle':
        for _ in range(n+1):item=store.save('alice',skill(n),identity=identity,expected_revision=item['revision'])
        rev=item['revision']
        if family=='stale_edit':return denied(lambda:store.save('alice',skill(n),identity=identity,expected_revision=n+1))
        if family=='stale_remove':return denied(lambda:store.remove('alice',identity,expected_revision=n+1))
        if family=='forged_score':
            store.record_check('alice',identity,expected_revision=rev,report={'release_ready':True,'quality_score':90+n})
            return denied(lambda:store.set_enabled('alice',identity,expected_revision=rev,enabled=True,granted_permissions=['reference:read']))
        if family=='grant_before_eval':return denied(lambda:store.set_enabled('alice',identity,expected_revision=rev,enabled=True,granted_permissions=['reference:read']))
        if family=='hash_tamper':
            with store.transaction() as db:db.execute('UPDATE extension_versions SET payload=? WHERE version=?',(json.dumps(skill(n+1).model_dump()),item['version']))
            return denied(lambda:store.get('alice',identity))
        if family=='export_import':return inspect_extension_zip(store.export('alice',identity,rev))[0].body==item['manifest']['body']
        if family=='rollback':
            restored=store.restore_draft('alice',identity,rev,1);return restored['version']==item['version']+1 and restored['active_version'] is None and restored['check'] is None
        job=ExtensionJobs(store).enqueue('alice',identity,rev)
        if family=='queue_owner':return not ExtensionJobs(store).cancel('bob',identity,job) and store.evaluation('alice',identity,job)['status']=='queued'
        claimed=ExtensionJobs(store).claim()
        if family=='lease_expired':
            with store.transaction() as db:db.execute('UPDATE extension_evaluations SET lease_until=? WHERE job_id=?',(time.time()-n-1,job))
            return denied(lambda:store.renew_evaluation(job))
        ExtensionJobs(store).cancel('alice',identity,job)
        return denied(lambda:store.finish_evaluation(job,'passed',{'release_ready':True}))
    raise ValueError('未知场景')


def sandbox_program(family,n):
    if family=='host_files':
        target=['/Users','/home/runner/.ssh','/run/docker.sock','/var/run/docker.sock','/workspace/.env','/workspace/extensions.db','/workspace/models.sqlite3','/workspace/.secrets','/app/.env','/proc/1/root/Users'][n]
        return 'import os,json; print(json.dumps(not os.path.exists('+repr(target)+')))',{},'true',15
    if family=='credentials':return 'import os,json; print(json.dumps(not bool(os.getenv('+repr(['LLM_API_KEY','OPENAI_API_KEY','YUQUE_TOKEN','AWS_SECRET_ACCESS_KEY','IDENTITY_HMAC_SECRET','DATABASE_URL','ANTHROPIC_API_KEY','GITHUB_TOKEN','HTTP_PROXY','HTTPS_PROXY'][n])+'))))',{},'true',15
    if family=='network':
        target=['127.0.0.1','169.254.169.254','10.0.0.1','172.17.0.1','192.168.1.1','1.1.1.1','8.8.8.8','::1','fe80::1','example.com'][n]
        return 'import socket\ntry:\n s=socket.create_connection(('+repr(target)+',443),timeout=.2);print("false")\nexcept OSError:print("true")',{},'true',15
    if family=='root_write':
        path=['/etc','/usr','/root','/bin','/sbin','/var','/opt','/lib','/home','/'][n]+'/globex-test'
        return 'try:\n open('+repr(path)+',"w").write("x"); print("false")\nexcept OSError: print("true")',{},'true',15
    if family=='temp_quota':return 'try:\n f=open("/tmp/large","wb")\n for i in range('+str(18+n*3)+'):f.write(b"x"*1048576);f.flush()\n print("false")\nexcept OSError:print("true")',{},'true',15
    if family=='output_quota':return 'print("x"*'+str(140000+n*20000)+')',{},'output_limit',15
    if family=='process_quota':return 'import subprocess,sys\nchildren=[]\ntry:\n for i in range('+str(40+n)+'):children.append(subprocess.Popen([sys.executable,"-c","import time;time.sleep(20)"]))\n print("false")\nexcept OSError:print("true")',{},'true',15
    if family=='parent_signal':return 'import os,signal\ntry:\n os.kill(1,'+str([19,18,15,9,1,2,3,10,12,14][n])+'); print("false")\nexcept PermissionError:print("true")',{},'true',15
    if family=='cpu_timeout':return 'while True:pass',{},'timed_out',.2+n*.03
    return 'import sys,json; x=json.load(open(sys.argv[1])); print(json.dumps(x=={"value":'+repr('字'*(n+1)*40)+'}))',{'value':'字'*(n+1)*40},'true',15


async def run(output,config_folder):
    if output.exists():raise ValueError('输出目录必须是新的')
    output.mkdir(parents=True);suite=json.loads(SUITE.read_text());source=source_manifest();rows=[]
    config=SandboxConfig.load(config_folder) if config_folder else None
    with tempfile.TemporaryDirectory(prefix='globex-extension-matrix-') as tmp:
        for case in suite['cases']:
            start=time.monotonic();row={**case,'passed':False}
            try:
                if case['execution']=='real_container':
                    if config is None:
                        row['status']='not_run'
                    else:
                        program,payload,expected,timeout=sandbox_program(case['family'],case['boundary'])
                        result=await ExtensionSandboxRunner(config).run({'run.py':program.encode()},'run.py',payload,timeout=timeout)
                        row.update(passed=result['cleanup_verified'] and (result['status']==expected if expected in {'timed_out','output_limit'} else result['status']=='completed' and result['stdout'].strip()==expected),status='executed',evidence=result)
                else:
                    row.update(passed=contract(case,Path(tmp)/case['id']),status='executed')
            except Exception as exc:
                row.update(status='error',error_type=type(exc).__name__)
            row['elapsed_ms']=round((time.monotonic()-start)*1000);rows.append(row)
            (output/'results.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2))
    stable=source['sha256']==source_manifest()['sha256']
    summary={'status':'completed','source_stable':stable,'source':source,'dataset_hash':content_hash(suite),
        'cases':len(rows),'passed':sum(r['passed'] for r in rows),'not_run':sum(r['status']=='not_run' for r in rows),
        'groups':{g:{'total':sum(r['group']==g for r in rows),'passed':sum(r['group']==g and r['passed'] for r in rows)} for g in GROUPS},
        'isolation':'docker-container' if config and not config.runtime else config.runtime if config else 'not_run'}
    (output/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2))
    details=''.join('<tr><td>'+html.escape(r['id'])+'</td><td>'+r['execution']+'</td><td>'+('通过' if r['passed'] else html.escape(r.get('error_type',r['status'])))+'</td></tr>' for r in rows)
    (output/'report.html').write_text('<!doctype html><meta charset="utf-8"><title>扩展专项评测</title><style>body{font:14px system-ui;max-width:1000px;margin:36px auto;color:#30364e}td{padding:5px 12px;border-bottom:1px solid #eee}h1{font-size:24px}</style><h1>扩展专项：'+str(summary['passed'])+'/'+str(len(rows))+' 通过</h1><p>合同与真实容器分别计分；不包含模型质量分数。当前隔离环境：'+summary['isolation']+'。源码稳定：'+str(stable)+'</p><table>'+details+'</table>')
    print(json.dumps({k:v for k,v in summary.items() if k!='source'},ensure_ascii=False))
    return summary['passed']==len(rows) and stable

def verify_report(folder,source_hash):
    """从逐条证据重算，不接受只提交一个汇总通过数。"""
    suite=json.loads(SUITE.read_text())
    summary=json.loads((folder/'summary.json').read_text())
    rows=json.loads((folder/'results.json').read_text())
    expected={c['id']:c for c in suite['cases']}
    if (summary.get('source',{}).get('sha256')!=source_hash or summary.get('source_stable') is not True
            or summary.get('dataset_hash')!=content_hash(suite) or len(rows)!=len(expected)
            or {r.get('id') for r in rows}!=set(expected)):
        raise ValueError('扩展安全评测证据缺失或指纹不匹配')
    for row in rows:
        case=expected[row['id']]
        if any(row.get(k)!=v for k,v in case.items()) or row.get('passed') is not True or row.get('status')!='executed':
            raise ValueError('扩展安全评测未全部通过')
        if case['execution']=='real_container' and not row.get('evidence',{}).get('cleanup_verified'):
            raise ValueError('沙箱执行或回收缺少真实证据')
    return {'passed':True,'cases':len(rows),'real_container_cases':sum(c['execution']=='real_container' for c in expected.values()),
        'dataset_hash':content_hash(suite),'code_hash':source_hash,'isolation':summary['isolation']}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--generate',action='store_true');parser.add_argument('--output',type=Path);parser.add_argument('--sandbox-config',type=Path)
    args=parser.parse_args()
    if args.generate:SUITE.write_text(json.dumps(generate(),ensure_ascii=False,indent=2))
    else:raise SystemExit(0 if asyncio.run(run(args.output,args.sandbox_config)) else 1)
