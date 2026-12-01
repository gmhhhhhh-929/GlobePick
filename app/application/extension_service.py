"""扩展管理服务：保存不会隐式启用；静态检查不能冒充质量评测。"""
from __future__ import annotations

from app.domain.extensions import ExtensionManifest
from app.infrastructure.extension_sandbox import sandbox_readiness, sandbox_interface_contract, SandboxConfig, ExtensionSandboxRunner
import asyncio
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import logging

logger = logging.getLogger(__name__)


class ExtensionService:
    def __init__(self, store, personal_skills):
        self.store = store
        self.personal_skills = personal_skills
        self._evaluations: set[asyncio.Task] = set()
        self._jobs: dict[str, asyncio.Task] = {}
        self.sandbox_config = SandboxConfig.load(store.path.parent)
        self.sandbox = ExtensionSandboxRunner(self.sandbox_config)
        self._script_tasks: set[asyncio.Task] = set()
        self.allow_agent_scripts = False
        self._sweeper = None
        from app.infrastructure.extension_connectors import ConnectorGateway
        self.connectors = ConnectorGateway(store)
        self.model_registry = None
        self.trial_runner = None
        from weakref import WeakSet
        self.agent_runners = WeakSet()

    def save(self,buyer,manifest,**kwargs):
        """页面组装插件时复制组件的不可变文件，原组件后续更新不会改变插件。"""
        if manifest.kind == 'plugin' and not kwargs.get('identity') and any(c.scripts or c.entrypoint for c in manifest.components):
            import io
            import zipfile
            from app.infrastructure.extension_import import inspect_extension_zip
            catalog=self.store.list(buyer);files={};components=[]
            for index,component in enumerate(manifest.components):
                candidate=component.model_copy(deep=True)
                if component.scripts or component.entrypoint:
                    source=next((i for i in catalog if i['manifest']==component.model_dump(mode='json')),None)
                    if source is None:
                        raise ValueError('带程序的组件必须选择当前账号已保存的精确版本，或上传完整插件包')
                    _,payload=inspect_extension_zip(self.store.export(buyer,source['id'],source['revision']))
                    prefix=f'components/{index}/'
                    for name,value in payload.items():
                        if name not in {'globex-extension.json','globex.plugin.json'}:
                            files[prefix+name]=value
                    if candidate.entrypoint:
                        candidate.entrypoint=prefix+candidate.entrypoint
                    for script in candidate.scripts:
                        script.entrypoint=prefix+script.entrypoint
                components.append(candidate)
            manifest=manifest.model_copy(update={'components':components})
            files['globex-extension.json']=manifest.model_dump_json().encode()
            buffer=io.BytesIO()
            with zipfile.ZipFile(buffer,'w',compression=zipfile.ZIP_DEFLATED) as archive:
                for name,value in files.items():
                    archive.writestr(name,value)
            inspect_extension_zip(buffer.getvalue())
            kwargs['package']=buffer.getvalue()
        return self.store.save(buyer,manifest,**kwargs)

    def component(self,buyer,identity,revision,key="main",*,active=False):
        from app.domain.extensions import content_hash
        item = self.store.get(buyer,identity)
        if item["revision"] != revision:
            from app.infrastructure.extension_store import ExtensionConflict
            raise ExtensionConflict("扩展版本已变化，请刷新")
        if active:
            items = self.store.active_components(buyer)
            selected = next((c for c in items if c["parent_id"] == identity and (key == c["id"] or key == c["id"].removeprefix(identity+"-"))),None)
            if selected is None:
                raise ValueError("扩展已更新、停用或未获得授权")
            return item,selected["id"].removeprefix(identity+"-"),ExtensionManifest.model_validate(selected["manifest"])
        manifest = ExtensionManifest.model_validate(item["manifest"])
        for component in manifest.components or [manifest]:
            part = content_hash({"kind":component.kind,"name":component.name})[:12]
            if key in {part,identity+"-"+part} or (key=="main" and manifest.kind!="plugin"):
                return item,part,component
        raise LookupError("组件不存在")

    def connector_binding(self,buyer,identity,revision,key="main",*,token=None,active=False):
        from app.domain.extensions import content_hash
        item,key,manifest = self.component(buyer,identity,revision,key,active=active)
        if manifest.kind != "connector":
            raise ValueError("请选择连接器组件")
        binding = self.connectors.bindings.bind(buyer,identity,key,content_hash(manifest.model_dump(mode="json")),token=token)
        binding["permitted_tools"] = sorted(self.connectors.allowed_tools(manifest))
        return binding

    async def check_connector(self,buyer,identity,revision,key="main"):
        from app.domain.extensions import content_hash
        item,key,manifest = await asyncio.to_thread(self.component,buyer,identity,revision,key)
        if manifest.kind != "connector":
            raise ValueError("请选择连接器组件")
        result = await self.connectors.check(buyer,identity,key,content_hash(manifest.model_dump(mode="json")),manifest)
        await asyncio.to_thread(self.component,buyer,identity,revision,key)
        return result

    def approve_connector(self,buyer,identity,revision,key,binding_revision,catalog_hash,names):
        from app.domain.extensions import content_hash
        _,key,manifest = self.component(buyer,identity,revision,key)
        if manifest.kind != "connector" or not set(names)<=self.connectors.allowed_tools(manifest):
            raise ValueError("工具未列入平台只读策略，请联系管理员核对工具权限")
        result=self.connectors.bindings.approve(buyer,identity,key,content_hash(manifest.model_dump(mode="json")),binding_revision,catalog_hash,names)
        result['permitted_tools']=sorted(self.connectors.allowed_tools(manifest))
        return result

    async def invoke_connector(self,buyer,identity,revision,key,name,arguments,*,active=False):
        from app.domain.extensions import content_hash
        _,key,manifest = await asyncio.to_thread(self.component,buyer,identity,revision,key,active=active)
        if manifest.kind != "connector":
            raise ValueError("请选择连接器组件")
        async def recheck():
            await asyncio.to_thread(self.component,buyer,identity,revision,key,active=active)
        return await self.connectors.invoke(buyer,identity,key,content_hash(manifest.model_dump(mode="json")),manifest,name,arguments,recheck=recheck)

    async def start(self):
        await asyncio.to_thread(self.ensure_worker)
        if not self.sandbox_config.enabled or self._sweeper is not None:
            return
        async def sweep():
            from aiodocker import Docker
            import aiohttp
            while True:
                try:
                    async with Docker(url="unix://" + self.sandbox_config.socket, timeout=aiohttp.ClientTimeout(total=10)) as docker:
                        await self.sandbox.reap(docker)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.warning("沙箱回收服务暂不可用，稍后重试")
                await asyncio.sleep(30)
        self._sweeper = asyncio.create_task(sweep())

    def catalog(self, buyer):
        legacy = self.personal_skills.list(buyer, body=True)
        return {
            "items": self.store.list(buyer),
            "active_components": self.store.active_components(buyer),
            "components": self.component_catalog(buyer),
            "personal_skills": legacy,
            "runtime": sandbox_readiness(self.sandbox_config).public(),
            "interface_contract": sandbox_interface_contract(),
            "market": "local_templates",
            "evaluations": self.store.evaluations(buyer),
        }

    def component_catalog(self,buyer):
        from app.domain.extensions import content_hash
        active={c['id'] for c in self.store.active_components(buyer)}
        return [{'parent_id':item['id'],'key':content_hash({'kind':c['kind'],'name':c['name']})[:12],
                 'manifest':c,'enabled':item['id']+'-'+content_hash({'kind':c['kind'],'name':c['name']})[:12] in active}
                for item in self.store.list(buyer) for c in item['manifest'].get('components',[])]

    def copy_component(self,buyer,identity,revision,key):
        import io
        import zipfile
        from app.infrastructure.extension_import import inspect_extension_zip
        _,_,manifest=self.component(buyer,identity,revision,key)
        _,files=inspect_extension_zip(self.store.export(buyer,identity,revision))
        files['globex-extension.json']=manifest.model_dump_json().encode()
        buffer=io.BytesIO()
        with zipfile.ZipFile(buffer,'w',compression=zipfile.ZIP_DEFLATED) as archive:
            for name,value in files.items():
                archive.writestr(name,value)
        return self.store.save(buyer,manifest,package=buffer.getvalue())

    def check(self, buyer, identity, expected_revision):
        item = self.store.get(buyer, identity)
        doc = ExtensionManifest.model_validate(item["manifest"])
        components = doc.components or [doc]
        checks = [{"name": "声明与权限合同", "passed": True, "detail": "仅接受已定义的扩展类型与权限字段"}]
        blockers = ["当前版本尚未完成质量评测，检查通过不代表可以启用"]
        if any(c.kind == "connector" for c in components):
            blockers.append("连接器需完成服务授权、工具合同冻结与出网策略验收")
        if any(c.transport == "stdio" for c in components) and not sandbox_readiness(self.sandbox_config).ready:
            blockers.append(sandbox_readiness(self.sandbox_config).reason)
        report = {"schema_version": "extension-check-v1", "static_passed": True, "checks": checks,
                  "quality_score": None, "release_ready": False, "blockers": blockers}
        return self.store.record_check(buyer, identity, expected_revision=expected_revision, report=report)

    async def run_script(self, buyer, identity, revision, script_id, input_data, *, active=False, component_id=None):
        manifest, files = await asyncio.to_thread(self.store.execution_package, buyer, identity, expected_revision=revision, active=active, expected_image=self.sandbox_config.image)
        if not active and component_id:
            _,_,manifest = await asyncio.to_thread(self.component,buyer,identity,revision,component_id)
        if active:
            items = await asyncio.to_thread(self.store.active_components, buyer, kind="skill")
            component = next((c for c in items if c["id"] == component_id and c["grant_revision"] == revision), None)
            if component is None:
                raise ValueError("技能授权已失效")
            from app.domain.extensions import ExtensionManifest
            manifest = ExtensionManifest.model_validate(component["manifest"])
        if manifest.kind != "skill":
            raise ValueError("请选择具体 Skill 的脚本；插件内组件尚不支持单独试运行")
        script = next((s for s in manifest.scripts if s.id == script_id), None)
        if script is None:
            raise ValueError("脚本未在当前版本声明")
        run = await asyncio.to_thread(self.store.start_script_run, buyer, identity, revision)
        task = asyncio.create_task(self.sandbox.run(files, script.entrypoint, input_data))
        self._script_tasks.add(task)
        result = {"status": "interrupted", "reason": "执行中断或授权已变更"}
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=0.25)
                # 停用、移除或更新会撤销正在执行的授权，必须连同容器一起终止。
                current = await asyncio.to_thread(self.store.get, buyer, identity)
                if current["revision"] != revision:
                    raise ValueError("扩展已更新或停用，执行已终止")
            result = await task
            if result['status']=='completed':
                from app.infrastructure.extension_artifacts import parse_artifacts
                try:
                    result['artifacts']=parse_artifacts(result.get('stdout',''))
                except ValueError as exc:
                    result.update(status='failed',reason=str(exc),artifacts=[])
            result['execution_id']=run
            return result
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self._script_tasks.discard(task)
            await asyncio.to_thread(self.store.finish_script_run, run, result)

    def ensure_worker(self):
        import subprocess
        from scripts.eval.harness.contracts import ROOT
        folder=self.store.path.parent.resolve()
        folder.mkdir(parents=True,exist_ok=True)
        # 工作进程脱离 API 生命周期，持久队列避免多实例重复领取同一任务。
        with (folder/'extension-worker.log').open('ab') as log:
            subprocess.Popen([sys.executable,'-m','scripts.extensions.worker','--data-dir',str(folder)],
                cwd=ROOT,stdin=subprocess.DEVNULL,stdout=log,stderr=log,start_new_session=True)

    async def start_evaluation(self, buyer, identity, expected_revision):
        from app.infrastructure.extension_jobs import ExtensionJobs
        item=await asyncio.to_thread(self.store.get,buyer,identity)
        if item['revision']!=expected_revision:
            raise ValueError('扩展已更新，请刷新')
        job=await asyncio.to_thread(ExtensionJobs(self.store).enqueue,buyer,identity,expected_revision)
        await asyncio.to_thread(self.ensure_worker)
        return {'job_id':job,'status':'queued','cases':600}

    async def cancel_evaluation(self, buyer, identity, job):
        from app.infrastructure.extension_jobs import ExtensionJobs
        await asyncio.to_thread(self.store.evaluation,buyer,identity,job)
        cancelled=await asyncio.to_thread(ExtensionJobs(self.store).cancel,buyer,identity,job)
        return {'cancelled':cancelled}

    def evaluation_report(self, buyer, identity, job):
        record = self.store.evaluation(buyer, identity, job)
        if record["status"] in {"running","queued"}:
            raise ValueError("评测尚未完成")
        folder = self.store.path.parent / "extension-evaluations" / record["job_id"]
        path = folder / 'overview.html'
        if not path.is_file():
            path = folder / "report" / "report.html"
        if not path.is_file():
            raise LookupError("此次评测未生成 HTML 报告，可能在开始前已中断")
        if path.stat().st_size > 10 * 1024 * 1024:
            raise ValueError("报告过大，请通过运维目录读取")
        return {"html": path.read_text(), "filename": f"extension-evaluation-{record['job_id']}.html"}

    async def _evaluate(self, job, item):
        from app.application.extension_evaluation import skill_evaluation_document, verify_quality_report
        from scripts.eval.harness.contracts import ROOT, source_manifest
        from scripts.eval.skill_suite import DEFAULT_SUITE, load_suite
        from app.infrastructure.capability_registry import validate
        folder = Path(tempfile.mkdtemp(prefix="globex-private-extension-eval-"))
        process = None
        owner = asyncio.current_task()
        async def heartbeat():
            try:
                while True:
                    await asyncio.sleep(15)
                    await asyncio.to_thread(self.store.renew_evaluation, job)
            except (ValueError, LookupError):
                # 覆盖连接预检和全部模型评测；撤销租约同时终止执行。
                owner.cancel()
        lease_task = asyncio.create_task(heartbeat())
        try:
            source = await asyncio.to_thread(source_manifest)
            # 安全矩阵单独计分，不能拿正文质量分覆盖容器或生命周期失败。
            with (folder/'security.log').open('wb') as log:
                process=await asyncio.create_subprocess_exec(sys.executable,'-m','scripts.eval.extensions_matrix',
                    '--output',str(folder/'security'),'--sandbox-config',str(self.store.path.parent.resolve()),
                    cwd=ROOT,stdout=log,stderr=log)
                async with asyncio.timeout(15*60):
                    await process.wait()
            from scripts.eval.extensions_matrix import verify_report
            security=await asyncio.to_thread(verify_report,folder/'security',source['sha256'])
            script_results = []
            from app.domain.extensions import content_hash, AgentOptions
            components = item['manifest'].get('components') or [item['manifest']]
            fingerprints = []
            model_bindings = {}
            active = await asyncio.to_thread(self.store.active_components,item['buyer'])
            for component in components:
                key=content_hash({'kind':component['kind'],'name':component['name']})[:12]
                if component['kind']=='connector':
                    binding=self.connector_binding(item['buyer'],item['id'],item['revision'],key)
                    if not binding['approved'] or binding['status']!='connected':
                        raise ValueError('请先检查连接器并授权需要的只读工具，再运行评测')
                    private=self.connectors.bindings.get(item['buyer'],item['id'],key,content_hash(component),secret=True)
                    async with self.connectors.connection(ExtensionManifest.model_validate(component),private) as client:
                        catalog=await client.catalog()
                    if content_hash(catalog)!=binding['catalog_hash']:
                        raise ValueError('MCP 工具目录已变化，请重新检查授权')
                    fingerprints.append({'component':key,'binding_revision':binding['revision'],'catalog_hash':binding['catalog_hash']})
                if component['kind']=='agent':
                    options=AgentOptions.model_validate(component.get('agent') or {})
                    if options.model_profile:
                        from app.infrastructure.model_registry import ModelRegistry
                        from app.infrastructure.settings import load_settings
                        from dataclasses import replace
                        registry=ModelRegistry(replace(load_settings(),data_dir=self.store.path.parent))
                        await registry.initialize()
                        snapshot=await registry.resolve(options.model_profile,options.model_window,options.model_thinking,buyer_id=item['buyer'])
                        if snapshot['profile_revision']!=options.model_revision:
                            raise ValueError('角色模型配置已变化，请重新选择')
                        await registry.runtime_for_snapshot(snapshot,item['buyer'])
                        model_bindings[snapshot['fingerprint']]={'profile_id':options.model_profile,'profile_revision':options.model_revision,
                            'window_id':options.model_window,'thinking':options.model_thinking,'buyer':item['buyer'],'data_dir':str(self.store.path.parent.resolve())}
                    for binding in [*options.skills,*options.connectors]:
                        if not any(c['id']==binding.id and c['version']==binding.version and c['content_hash']==binding.content_hash for c in active):
                            raise ValueError('角色绑定的扩展已更新或未启用')
                for script in component.get('scripts',[]):
                    for example in script["examples"]:
                        executed = await self.run_script(item["buyer"], item["id"], item["revision"], script["id"], example["input"], component_id=key)
                        try:
                            passed = executed["status"] == "completed" and json.loads(executed["stdout"]) == example["expected"] and executed["cleanup_verified"]
                        except (ValueError, KeyError):
                            passed = False
                        script_results.append({"script": script["id"], "passed": passed, "run": executed})
                        await asyncio.to_thread(self.store.renew_evaluation, job)
                (folder / "script-results.json").write_text(json.dumps(script_results, ensure_ascii=False))
                if not all(r["passed"] for r in script_results):
                    raise ValueError("脚本沙箱样例未全部通过，请查看执行结果后修复")
            combined={**item['manifest'],'body':'\n\n'.join(c.get('body','') for c in components) or '仅使用已授权的只读连接器；遵守买家本轮约束。'}
            if len(combined['body'])>12000:
                raise ValueError('插件参考正文合计超过当前质量评测上限 12000 字符，请拆分插件')
            document = validate(skill_evaluation_document(item, combined))
            (folder / "candidate.json").write_text(json.dumps(document, ensure_ascii=False))
            # 每个指定模型单独跑同一完整矩阵；不能用 Flash 的分数替代另一个模型。
            profiles=[None,*model_bindings.values()]
            qualities=[]
            for index,profile in enumerate(profiles):
                destination=folder/('report' if index==0 else f'report-model-{index}')
                extra=[]
                if profile:
                    binding_file=folder/f'model-binding-{index}.json'
                    binding_file.write_text(json.dumps(profile,ensure_ascii=False));binding_file.chmod(0o600)
                    extra=['--model-binding',str(binding_file)]
                with (folder/f'worker-{index}.log').open('wb') as log:
                    process=await asyncio.create_subprocess_exec(sys.executable,'-m','scripts.eval.run_skill_suite',
                        '--mode','model','--profile','all','--candidate-skill',str(folder/'candidate.json'),
                        '--output',str(destination),*extra,cwd=ROOT,stdout=log,stderr=log,
                        env={**os.environ,'LLM_MODEL':'qwen3.8-flash','LLM_FALLBACK_MODEL':''})
                    async with asyncio.timeout(6*3600):
                        while process.returncode is None:
                            try:
                                await asyncio.wait_for(process.wait(),20)
                            except TimeoutError:
                                pass
                            await asyncio.to_thread(self.store.renew_evaluation,job)
                if source['sha256']!=(await asyncio.to_thread(source_manifest))['sha256']:
                    raise ValueError('评测期间源码发生变化，请重跑')
                qualities.append(await asyncio.to_thread(verify_quality_report,destination,candidate_document=document,
                    dataset=load_suite(DEFAULT_SUITE),expected_source_hash=source['sha256']))
            quality={**qualities[0],'passed':all(q['passed'] for q in qualities),
                'quality_score':min(q['quality_score'] for q in qualities),'model_reports':qualities,
                'model_fingerprints':list(model_bindings)}
            report = {"schema_version": "extension-check-v1", "static_passed": True,
                      **quality, "release_ready": quality["passed"], "checks": [],
                      "extension_security": security,
                      "connector_fingerprints": fingerprints,
                      "script_tests_passed": bool(script_results) and all(r["passed"] for r in script_results),
                      "sandbox_policy": "docker-isolated-v1" if script_results else None,
                      "sandbox_image": self.sandbox_config.image if script_results else None,
                      "sandbox_runtime": self.sandbox_config.runtime if script_results else None}
            for fingerprint in fingerprints:
                latest=self.connector_binding(item['buyer'],item['id'],item['revision'],fingerprint['component'])
                if latest['revision']!=fingerprint['binding_revision'] or latest['catalog_hash']!=fingerprint['catalog_hash']:
                    raise ValueError('评测期间连接器授权变化，请重跑')
            await asyncio.to_thread(self.store.finish_evaluation, job, "passed" if quality["passed"] else "failed", report)
            import html
            cards=''.join('<li>模型组 '+str(index+1)+'：'+str(q['quality_score'])+' 分；'+('通过' if q['passed'] else '未通过')+'</li>' for index,q in enumerate(qualities))
            (folder/'overview.html').write_text('<!doctype html><meta charset="utf-8"><title>扩展评测汇总</title>'
                '<style>body{max-width:900px;margin:40px auto;font:15px system-ui}pre{white-space:pre-wrap}</style>'
                '<h1>'+('通过，等待人工启用' if quality['passed'] else '未通过')+'</h1>'
                '<p>安全专项 600 / 600；其中真实容器 100 条。各模型均运行完整正文质量矩阵。</p><ul>'+cards+'</ul>'
                '<p>正文质量范围：只读检索、约束遵循；不代表完整交易或所有外部工具的业务准确性。</p>'
                '<pre>'+html.escape(json.dumps(report,ensure_ascii=False,indent=2))+'</pre>')
        except BaseException as exc:
            message = str(exc) if isinstance(exc, ValueError) else "评测中断，请稍后重试；未授权启用"
            import html
            report_folder=folder/'report';report_folder.mkdir(exist_ok=True)
            if not (report_folder/'report.html').exists():
                (report_folder/'report.html').write_text('<!doctype html><meta charset="utf-8"><title>扩展评测未通过</title><h1>未通过</h1><p>'+html.escape(message)+'</p>')
            await asyncio.to_thread(self.store.fail_evaluation, job, message)
            if isinstance(exc, asyncio.CancelledError):
                raise
        finally:
            lease_task.cancel()
            await asyncio.gather(lease_task, return_exceptions=True)
            if process and process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 5)
                except TimeoutError:
                    process.kill()
                    await process.wait()
            # 用户草稿与私有结果只保留到账号数据目录，不进入公开验收目录或日志。
            destination = self.store.path.parent / "extension-evaluations" / job
            destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                await asyncio.to_thread(shutil.move, str(folder), str(destination))
            except OSError:
                # 保留原临时目录，不打印草稿或文件内容；不会因此批准扩展。
                logger.error("扩展评测归档失败，私有临时目录保留，job=%s", job)

    async def close(self):
        tasks = list(self._evaluations | self._script_tasks)
        if self._sweeper:
            tasks.append(self._sweeper)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
