"""经 Docker API 转接 MCP stdio；无宿主子进程、环境继承或直接出网。"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
import io
import tarfile
import uuid

import aiohttp
import anyio
from aiodocker import Docker
from aiodocker.exceptions import DockerError
from mcp import ClientSession, types
from mcp.shared.message import SessionMessage

from app.infrastructure.extension_sandbox import (
    SandboxConfig, ExtensionSandboxUnavailable, BoundedDockerBackend, container_spec, verify_container,
)

MAX_PROTOCOL = 512 * 1024


class SandboxMCPClient:
    def __init__(self,session):
        self._session=session

    async def catalog(self):
        from app.infrastructure.extension_connectors import RestrictedMCPClient
        return await RestrictedMCPClient.catalog(self)


@asynccontextmanager
async def stdio_connection(store,manifest,binding):
    config = SandboxConfig.load(store.path.parent)
    if not config.enabled:
        raise ExtensionSandboxUnavailable('stdio MCP 需要管理员配置隔离执行环境')
    if binding.get('token'):
        raise ValueError('不向上传的 stdio 程序注入永久令牌，请使用受限 HTTP 连接器')
    item = await asyncio.to_thread(store.get,binding['buyer'],binding['parent'])
    _,files = await asyncio.to_thread(store.execution_package,binding['buyer'],binding['parent'],expected_revision=item['revision'])
    if manifest.entrypoint not in files:
        raise ValueError('MCP 入口不在当前不可变包中')
    run = await asyncio.to_thread(store.start_script_run,binding['buyer'],binding['parent'],item['revision'])
    name = 'globex-ext-'+uuid.uuid4().hex
    docker = Docker(url='unix://'+config.socket,timeout=aiohttp.ClientTimeout(total=30))
    container=None
    completed=False
    try:
        async with asyncio.timeout(40):
            spec=container_spec(config,run)
            container=await docker.containers.create(spec,name=name)
            await container.start()
            verify_container(await container.show(),spec)
            buffer=io.BytesIO()
            with tarfile.open(fileobj=buffer,mode='w') as archive:
                for path,value in files.items():
                    member=tarfile.TarInfo('package/'+path);member.size=len(value);member.mode=0o444
                    archive.addfile(member,io.BytesIO(value))
            backend=BoundedDockerBackend(container,'/workspace/package')
            await backend.upload_archive(buffer.getvalue())
            command = ['/usr/local/bin/python','-I','-B'] if manifest.entrypoint.endswith('.py') else ['/usr/local/bin/node','--disable-proto=throw']
            execution=await container.exec(cmd=[*command,'/workspace/package/'+manifest.entrypoint],stdin=True,user='65532:65532',workdir='/workspace/package')
            incoming_send,incoming_receive=anyio.create_memory_object_stream(16)
            outgoing_send,outgoing_receive=anyio.create_memory_object_stream(16)
            async with execution.start() as stream:
                async def read():
                    total,buffer=0,bytearray()
                    async with incoming_send:
                        while (part:=await stream.read_out()) is not None:
                            total+=len(part.data)
                            if total>MAX_PROTOCOL:
                                raise ValueError('MCP 输出超过 512 KiB')
                            if part.stream!=1:
                                continue  # 不将扩展 stderr 写入宿主日志。
                            buffer.extend(part.data)
                            while b'\n' in buffer:
                                line,_,rest=buffer.partition(b'\n');buffer=bytearray(rest)
                                if line.strip():
                                    await incoming_send.send(SessionMessage(types.JSONRPCMessage.model_validate_json(line)))
                async def write():
                    total=0
                    async with outgoing_receive:
                        async for message in outgoing_receive:
                            payload=(message.message.model_dump_json(by_alias=True,exclude_none=True)+'\n').encode()
                            total+=len(payload)
                            if total>MAX_PROTOCOL:
                                raise ValueError('MCP 请求超过 512 KiB')
                            await stream.write_in(payload)
                async def revoke():
                    while True:
                        await asyncio.sleep(.5)
                        current=await asyncio.to_thread(store.get,binding['buyer'],binding['parent'])
                        if current['revision']!=item['revision']:
                            raise ValueError('MCP 授权已变化，终止沙箱')
                async with anyio.create_task_group() as group:
                    group.start_soon(read);group.start_soon(write);group.start_soon(revoke)
                    try:
                        async with ClientSession(incoming_receive,outgoing_send,read_timeout_seconds=timedelta(seconds=20)) as session:
                            await session.initialize()
                            yield SandboxMCPClient(session)
                            completed=True
                    finally:
                        group.cancel_scope.cancel()
    finally:
        cleaned=False
        async def cleanup():
            target=container or docker.containers.container(name)
            try:
                await target.delete(force=True,v=True)
            except DockerError as exc:
                if exc.status!=404:
                    raise
            try:
                await docker.containers.get(name)
            except DockerError as exc:
                if exc.status==404:
                    return True
                raise
            return False
        try:
            cleaned=await asyncio.shield(asyncio.wait_for(cleanup(),15))
        finally:
            await docker.close()
            await asyncio.to_thread(store.finish_script_run,run,{'status':'completed' if completed and cleaned else 'failed','cleanup_verified':cleaned,'transport':'stdio'})
        if not cleaned:
            raise ExtensionSandboxUnavailable('MCP 容器销毁未确认，不交付结果')
