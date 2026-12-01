"""扩展页面接口；每个读写入口均绑定当前账号，客户端无评测分数写入口。"""
import asyncio
import base64
import binascii
import json
from urllib.parse import urlsplit

from fastapi import HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.domain.extensions import ExtensionManifest
from app.infrastructure.extension_import import inspect_extension_zip, inspect_skill_markdown, MAX_UPLOAD
from app.infrastructure.extension_store import ExtensionConflict
from app.presentation.identity import require_buyer, identity_policy
from app.infrastructure.extension_sandbox import ExtensionSandboxUnavailable


class ExtensionWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    manifest: ExtensionManifest
    expected_revision: int | None = Field(default=None, ge=1)


class ExtensionAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1)


class ExtensionEnable(ExtensionAction):
    enabled: bool
    granted_permissions: list[str] = Field(default_factory=list, max_length=80)


class ExtensionUpload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data_base64: str = Field(min_length=1, max_length=4 * ((MAX_UPLOAD + 2) // 3))


class ScriptRunRequest(ExtensionAction):
    script_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    input: dict = Field(default_factory=dict)
    component: str | None = Field(default=None,max_length=150)


class ConnectorAction(ExtensionAction):
    component: str = Field(default="main",max_length=150)


class AgentTry(ConnectorAction):
    demands: str = Field(min_length=1,max_length=6000)


class ConnectorCredential(ConnectorAction):
    token: str | None = Field(default=None,max_length=8192,repr=False)


class ConnectorApproval(ConnectorAction):
    binding_revision: int = Field(ge=1)
    catalog_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    tools: list[str] = Field(min_length=1,max_length=100)


class ConnectorInvoke(ConnectorAction):
    tool: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,100}$")
    arguments: dict = Field(default_factory=dict)


class RestoreVersion(ExtensionAction):
    version: int = Field(ge=1)


class ComponentSwitch(ExtensionAction):
    component: str = Field(pattern=r"^[a-f0-9]{12}$")
    enabled: bool


def require_sandbox_identity(request, service):
    if identity_policy(request).mode == "hmac":
        return
    local = {"127.0.0.1", "localhost", "::1"}
    origin = request.headers.get("origin")
    if not (service.sandbox_config.local_demo and request.client and request.client.host in local
            and request.url.hostname in local and (not origin or urlsplit(origin).hostname in local)):
        raise HTTPException(403, "脚本执行需要签名身份；本机演示需管理员显式开启")


def register_extension_routes(api, get_service):
    async def external(request,buyer_id,operation):
        buyer = await require_buyer(request,buyer_id)
        service = get_service()
        if service is None:
            raise HTTPException(503,"扩展服务暂未就绪")
        require_sandbox_identity(request,service)
        try:
            return await operation(service,buyer)
        except ExtensionConflict as exc:
            raise HTTPException(409,str(exc)) from None
        except LookupError:
            raise HTTPException(404,"扩展或组件不存在") from None
        except ValueError as exc:
            # 外部 Schema 错误可能包含参数原文，统一避免回显凭据和用户输入。
            from jsonschema.exceptions import ValidationError
            raise HTTPException(422,"工具参数不符合冻结 Schema" if isinstance(exc,ValidationError) else str(exc)) from None
        except Exception:
            raise HTTPException(502,"连接器请求失败，请检查地址、凭据或服务状态；未执行自动重试") from None

    @api.post("/commerce/extensions/{identity}/component/copy")
    async def copy_component(identity: str,body: ConnectorAction,request: Request,buyer_id: str=Query(min_length=1)):
        return await call(request,buyer_id,lambda s,b:{'item':s.copy_component(b,identity,body.expected_revision,body.component)})

    @api.get("/commerce/extensions/{identity}/runs/{run}/artifacts/{name}")
    async def artifact(identity: str,run: str,name: str,request: Request,buyer_id: str=Query(min_length=1)):
        return await call(request,buyer_id,lambda s,b:s.store.artifact(b,identity,run,name))

    @api.get("/commerce/extensions/agent-runs")
    async def agent_runs(request: Request,buyer_id: str=Query(min_length=1)):
        from app.application.extension_agents import AgentRunStore
        return await call(request,buyer_id,lambda s,b:{'runs':AgentRunStore(s.store).list(b)})

    @api.post("/commerce/extensions/agent-runs/{run}/cancel")
    async def cancel_agent(run: str,request: Request,buyer_id: str=Query(min_length=1)):
        async def operation(s,b):
            from app.application.extension_agents import AgentRunStore
            if not any(r['id']==run for r in AgentRunStore(s.store).list(b)):
                raise LookupError('任务不存在或不属于当前账号')
            results=[await runner.cancel(b,run) for runner in s.agent_runners]
            return {'cancelled':any(r['cancelled'] for r in results)}
        return await external(request,buyer_id,operation)

    @api.post("/commerce/extensions/{identity}/agent/try")
    async def try_agent(identity: str,body: AgentTry,request: Request,buyer_id: str=Query(min_length=1)):
        async def operation(service,buyer):
            if service.trial_runner is None:
                raise ValueError('智能体执行环境尚未就绪')
            # 独立 task 保存试用预算与上下文，不能污染同一个请求里的其它调用。
            return await asyncio.create_task(service.trial_runner.try_draft(buyer,identity,body.expected_revision,body.component,body.demands))
        return await external(request,buyer_id,operation)

    @api.post("/commerce/extensions/{identity}/connector/bind")
    async def bind_connector(identity: str,body: ConnectorCredential,request: Request,buyer_id: str=Query(min_length=1)):
        async def operation(service,buyer):
            return await asyncio.to_thread(service.connector_binding,buyer,identity,body.expected_revision,body.component,token=body.token)
        return await external(request,buyer_id,operation)

    @api.post("/commerce/extensions/{identity}/connector/check")
    async def check_connector(identity: str,body: ConnectorAction,request: Request,buyer_id: str=Query(min_length=1)):
        return await external(request,buyer_id,lambda s,b:s.check_connector(b,identity,body.expected_revision,body.component))

    @api.post("/commerce/extensions/{identity}/connector/authorize")
    async def authorize_connector(identity: str,body: ConnectorApproval,request: Request,buyer_id: str=Query(min_length=1)):
        async def operation(service,buyer):
            return await asyncio.to_thread(service.approve_connector,buyer,identity,body.expected_revision,body.component,body.binding_revision,body.catalog_hash,body.tools)
        return await external(request,buyer_id,operation)

    @api.post("/commerce/extensions/{identity}/connector/try")
    async def try_connector(identity: str,body: ConnectorInvoke,request: Request,buyer_id: str=Query(min_length=1)):
        return await external(request,buyer_id,lambda s,b:s.invoke_connector(b,identity,body.expected_revision,body.component,body.tool,body.arguments))

    async def call(request, buyer_id, operation):
        buyer = await require_buyer(request, buyer_id)
        service = get_service()
        if service is None:
            raise HTTPException(503, "扩展服务暂未就绪")
        try:
            return await asyncio.to_thread(operation, service, buyer)
        except ExtensionConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.get("/commerce/extensions")
    async def catalog(request: Request, buyer_id: str = Query(min_length=1)):
        return await call(request, buyer_id, lambda service, buyer: service.catalog(buyer))

    @api.get("/commerce/extensions/{identity}/versions")
    async def versions(identity: str,request: Request,buyer_id: str=Query(min_length=1)):
        return await call(request,buyer_id,lambda s,b:{"versions":s.store.versions(b,identity),**s.store.history(b,identity)})

    @api.post("/commerce/extensions/{identity}/restore")
    async def restore(identity: str,body: RestoreVersion,request: Request,buyer_id: str=Query(min_length=1)):
        return await call(request,buyer_id,lambda s,b:{"item":s.store.restore_draft(b,identity,body.expected_revision,body.version)})

    @api.post("/commerce/extensions/{identity}/export")
    async def export(identity: str,body: ExtensionAction,request: Request,buyer_id: str=Query(min_length=1)):
        return await call(request,buyer_id,lambda s,b:{"filename":"globex-extension.zip","data_base64":base64.b64encode(s.store.export(b,identity,body.expected_revision)).decode()})

    @api.post("/commerce/extensions/{identity}/component")
    async def component_switch(identity: str,body: ComponentSwitch,request: Request,buyer_id: str=Query(min_length=1)):
        return await call(request,buyer_id,lambda s,b:{"item":s.store.set_component(b,identity,body.expected_revision,body.component,body.enabled)})

    @api.post("/commerce/extensions")
    async def create(body: ExtensionWrite, request: Request, buyer_id: str = Query(min_length=1)):
        return await call(request, buyer_id, lambda service, buyer: {"item": service.save(buyer, body.manifest)})

    @api.post("/commerce/extensions/import")
    async def upload(body: ExtensionUpload, request: Request, buyer_id: str = Query(min_length=1)):
        def operation(service, buyer):
            try:
                data = base64.b64decode(body.data_base64, validate=True)
            except binascii.Error as exc:
                raise ValueError("文件编码无效") from exc
            manifest, files = inspect_extension_zip(data)
            return {"item": service.store.save(buyer, manifest, package=data), "files_checked": len(files)}
        return await call(request, buyer_id, operation)

    @api.put("/commerce/extensions/{identity}")
    async def update(identity: str, body: ExtensionWrite, request: Request, buyer_id: str = Query(min_length=1)):
        if body.expected_revision is None:
            raise HTTPException(422, "编辑需要原修订号")
        return await call(request, buyer_id, lambda service, buyer: {"item": service.save(buyer, body.manifest,
            identity=identity, expected_revision=body.expected_revision)})

    @api.post("/commerce/extensions/import-json")
    async def import_json(body: ExtensionUpload,request: Request,buyer_id: str=Query(min_length=1)):
        def operation(service,buyer):
            try:
                raw=base64.b64decode(body.data_base64,validate=True)
            except binascii.Error as exc:
                raise ValueError('文件编码无效') from exc
            if len(raw)>256*1024:
                raise ValueError('JSON 清单不能超过 256 KiB')
            return {'item':service.save(buyer,ExtensionManifest.model_validate_json(raw))}
        return await call(request,buyer_id,operation)

    @api.post("/commerce/extensions/import-skill")
    async def import_skill(body: ExtensionUpload, request: Request, buyer_id: str = Query(min_length=1)):
        def operation(service, buyer):
            try:
                data = base64.b64decode(body.data_base64, validate=True)
            except binascii.Error as exc:
                raise ValueError("文件编码无效") from exc
            return {"item": service.store.save(buyer, inspect_skill_markdown(data))}
        return await call(request, buyer_id, operation)

    @api.post("/commerce/extensions/{identity}/check")
    async def check(identity: str, body: ExtensionAction, request: Request, buyer_id: str = Query(min_length=1)):
        return await call(request, buyer_id, lambda service, buyer: {"item": service.check(buyer, identity, body.expected_revision)})

    @api.post("/commerce/extensions/{identity}/enabled")
    async def enable(identity: str, body: ExtensionEnable, request: Request, buyer_id: str = Query(min_length=1)):
        return await call(request, buyer_id, lambda service, buyer: {"item": service.store.set_enabled(buyer, identity,
            expected_revision=body.expected_revision, enabled=body.enabled, granted_permissions=body.granted_permissions)})

    @api.post("/commerce/extensions/{identity}/evaluate")
    async def evaluate(identity: str, body: ExtensionAction, request: Request, buyer_id: str = Query(min_length=1)):
        buyer = await require_buyer(request, buyer_id)
        service = get_service()
        if service is None:
            raise HTTPException(503, "扩展服务暂未就绪")
        try:
            item = await asyncio.to_thread(service.store.get, buyer, identity)
            if any(c.get("scripts") or c["kind"] in {"connector","agent"} for c in item["manifest"].get("components") or [item["manifest"]]):
                require_sandbox_identity(request, service)
            return await service.start_evaluation(buyer, identity, body.expected_revision)
        except ExtensionConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.post("/commerce/extensions/{identity}/try-script")
    async def try_script(identity: str, body: ScriptRunRequest, request: Request, buyer_id: str = Query(min_length=1)):
        buyer = await require_buyer(request, buyer_id)
        service = get_service()
        if service is None:
            raise HTTPException(503, "扩展服务暂未就绪")
        require_sandbox_identity(request, service)
        if len(json.dumps(body.input).encode()) > 16384:
            raise HTTPException(422, "输入不能超过 16 KiB")
        try:
            return await service.run_script(buyer, identity, body.expected_revision, body.script_id, body.input, component_id=body.component)
        except ExtensionConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ExtensionSandboxUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.delete("/commerce/extensions/{identity}")
    async def remove(identity: str, request: Request, buyer_id: str = Query(min_length=1), expected_revision: int = Query(ge=1)):
        def operation(service, buyer):
            service.store.remove(buyer, identity, expected_revision=expected_revision)
            return {"removed": True}
        return await call(request, buyer_id, operation)

    @api.get("/commerce/extensions/{identity}/evaluations/{job}/report")
    async def report(identity: str, job: str, request: Request, buyer_id: str = Query(min_length=1)):
        return await call(request, buyer_id, lambda service, buyer: service.evaluation_report(buyer, identity, job))

    @api.post("/commerce/extensions/{identity}/evaluations/{job}/cancel")
    async def cancel_evaluation(identity: str, job: str, request: Request, buyer_id: str = Query(min_length=1)):
        buyer = await require_buyer(request, buyer_id)
        service = get_service()
        if service is None:
            raise HTTPException(503, "扩展服务暂未就绪")
        try:
            return await service.cancel_evaluation(buyer, identity, job)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
