"""AgentScope DockerBackend：固定策略、一次性容器，绝不回退到宿主执行。"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import importlib.util
import io
import json
from pathlib import Path
import re
import tarfile
import time
import uuid

import aiohttp
import httpx
from agentscope.tool import BackendBase, ExecResult
from agentscope.workspace import DockerBackend

LABEL = "io.globex.extension-sandbox"
MAX_OUTPUT = 128 * 1024
MAX_INPUT = 16 * 1024
TIMEOUT = 15
TTL = 120


class ExtensionSandboxUnavailable(RuntimeError):
    pass


class SandboxLimitExceeded(ValueError):
    pass


@dataclass(frozen=True)
class SandboxConfig:
    image: str = ""
    socket: str = "/var/run/docker.sock"
    enabled: bool = False
    local_demo: bool = False
    runtime: str = ""

    @classmethod
    def load(cls, folder: Path):
        path = folder / "extension-sandbox.json"
        if not path.exists():
            return cls()
        try:
            value = json.loads(path.read_text())
            config = cls(**value)
            if (type(config.enabled) is not bool or type(config.local_demo) is not bool
                    or not re.fullmatch(r"(?:[^\s]+@)?sha256:[0-9a-f]{64}", config.image)
                    or not Path(config.socket).is_absolute()
                    or config.runtime not in {"", "runsc", "kata-runtime"}):
                raise ValueError()
            return config
        except (ValueError, TypeError, OSError) as exc:
            raise ExtensionSandboxUnavailable("沙箱配置无效：需固定镜像摘要与本机 Unix socket") from exc


@dataclass(frozen=True)
class SandboxReadiness:
    interface: str
    interface_available: bool
    sdk_available: bool
    ready: bool
    reason: str

    def public(self):
        return dict(vars(self))


def sandbox_readiness(config: SandboxConfig | None = None) -> SandboxReadiness:
    config = config or SandboxConfig()
    sdk = importlib.util.find_spec("aiodocker") is not None
    ready, reason = False, "尚未配置沙箱；运行 scripts.setup_extension_sandbox 完成准备"
    if config.enabled and sdk:
        if not config.local_demo and config.runtime not in {"runsc","kata-runtime"}:
            return SandboxReadiness("AgentScope DockerBackend", True, sdk, False, "生产执行需配置 runsc 或 kata-runtime；普通容器仅限显式本机演示")
        try:
            with httpx.Client(transport=httpx.HTTPTransport(uds=config.socket), base_url="http://docker", timeout=2) as client:
                client.get("/_ping").raise_for_status()
                client.get("/images/" + config.image + "/json").raise_for_status()
                if config.runtime and config.runtime not in client.get("/info").json().get("Runtimes", {}):
                    return SandboxReadiness("AgentScope DockerBackend", True, sdk, False, "目标隔离运行时未安装，拒绝执行")
            ready, reason = True, "独立容器 · 禁网 · 无宿主挂载 · 只读系统 · 限时销毁；当前为容器隔离"
        except (httpx.HTTPError, OSError):
            reason = "容器服务或固定镜像不可用；拒绝执行，不回退到宿主"
    return SandboxReadiness("AgentScope DockerBackend", True, sdk, ready, reason)


def sandbox_interface_contract():
    return {"workspace_is_native": True, "backend_is_native": issubclass(DockerBackend, BackendBase),
            "backend_operations": ["exec_shell", "read_file", "write_file"],
            "default_close": "destroy", "local_fallback": False,
            "isolation": "docker-container", "opensandbox_required": False}


class BoundedDockerBackend(DockerBackend):
    """复用原生文件接口；补充流式输出上限、明确非 root 身份与退出码。"""
    async def exec_shell(self, command, *, cwd=None, timeout=None):
        async def run():
            execution = await self._container.exec(cmd=command, workdir=cwd or self._workdir, user="65532:65532")
            stdout, stderr = bytearray(), bytearray()
            async with execution.start() as stream:
                while (part := await stream.read_out()) is not None:
                    if len(stdout) + len(stderr) + len(part.data) > MAX_OUTPUT:
                        raise SandboxLimitExceeded("脚本输出超过 128 KiB，已终止")
                    (stdout if part.stream == 1 else stderr).extend(part.data)
            status = await execution.inspect()
            code = status.get("ExitCode")
            return ExecResult(exit_code=code if isinstance(code, int) else -1, stdout=bytes(stdout), stderr=bytes(stderr))
        # 超时由外层销毁整个容器，不能只关闭输出流让脚本继续跑。
        return await asyncio.wait_for(run(), timeout=min(timeout or TIMEOUT, TIMEOUT))

    async def upload_archive(self, payload: bytes):
        # Docker archive API 拒绝只读根目录下的 tmpfs；通过容器内固定程序写入。
        # 长度有上限，入口代码是平台常量；上传文件本身不会在这个步骤执行。
        program = """import io,sys,tarfile,pathlib
data=sys.stdin.buffer.read(int(sys.argv[1]))
with tarfile.open(fileobj=io.BytesIO(data)) as archive:
 for member in archive:
  if not member.isfile() or member.name.startswith('/') or any(p in ('..','.') for p in member.name.split('/')): raise ValueError('invalid upload')
  path=pathlib.Path('/workspace')/member.name
  path.parent.mkdir(parents=True,exist_ok=True)
  path.write_bytes(archive.extractfile(member).read())
"""
        execution = await self._container.exec(cmd=["/usr/local/bin/python", "-I", "-B", "-c", program, str(len(payload))], stdin=True, user="65532:65532", workdir="/workspace")
        async with execution.start() as stream:
            for start in range(0, len(payload), 65536):
                await stream.write_in(payload[start:start + 65536])
            while (part := await stream.read_out()) is not None:
                if part.data:
                    raise ExtensionSandboxUnavailable("沙箱文件传输失败")
        if (await execution.inspect()).get("ExitCode") != 0:
            raise ExtensionSandboxUnavailable("沙箱文件传输失败")


def container_spec(config: SandboxConfig, run_id: str):
    if not config.local_demo and config.runtime not in {"runsc","kata-runtime"}:
        raise ExtensionSandboxUnavailable("生产执行需要独立沙箱运行时；不回退普通 Docker")
    return {
        "Image": config.image, "User": "0:0", "WorkingDir": "/workspace", "NetworkDisabled": True,
        # PID 1 仅作可信寿命计时器；脚本以另一个 UID 执行，不能停止或修改它。
        "Entrypoint": ["/usr/local/bin/python", "-I", "-B", "-c"],
        "Cmd": [f"import time; time.sleep({TTL})"],
        "Env": ["PATH=/usr/local/bin:/usr/bin:/bin", "HOME=/workspace", "LANG=C.UTF-8", "GPG_KEY=", "PYTHON_VERSION=", "PYTHON_SHA256="],
        "Labels": {LABEL: "v1", "io.globex.run": run_id, "io.globex.expires": str(time.time() + TTL)},
        "HostConfig": {
            **({"Runtime":config.runtime} if config.runtime else {}),
            "NetworkMode": "none", "ReadonlyRootfs": True, "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"], "Privileged": False,
            "Memory": 256 * 1024 * 1024, "MemorySwap": 256 * 1024 * 1024,
            "NanoCpus": 500_000_000, "PidsLimit": 32,
            "Tmpfs": {"/workspace": "rw,noexec,nosuid,nodev,size=67108864,uid=65532,gid=65532,mode=0700",
                      "/tmp": "rw,noexec,nosuid,nodev,size=16777216,mode=1777"},
            "Ulimits": [{"Name": "nofile", "Soft": 128, "Hard": 128}, {"Name": "core", "Soft": 0, "Hard": 0}],
            "LogConfig": {"Type": "none"}, "AutoRemove": True, "RestartPolicy": {"Name": "no"},
        },
    }


def verify_container(actual: dict, expected: dict):
    """不只发配置：在写入、运行不可信包之前核实 Docker 实际采用的限制。"""
    host, config = actual["HostConfig"], actual["Config"]
    if expected["HostConfig"].get("Runtime") and host.get("Runtime") != expected["HostConfig"]["Runtime"]:
        raise ExtensionSandboxUnavailable("隔离运行时与配置不符，拒绝执行")
    for key in ("NetworkMode", "ReadonlyRootfs", "CapDrop", "Memory", "MemorySwap", "NanoCpus", "PidsLimit", "AutoRemove", "Tmpfs"):
        if host.get(key) != expected["HostConfig"][key]:
            raise ExtensionSandboxUnavailable("沙箱隔离条件未生效：" + key)
    if (host.get("Privileged") or host.get("Binds") or host.get("PortBindings") or host.get("Devices")
            or host.get("PidMode") or host.get("IpcMode") == "host"
            or not any(v in {"no-new-privileges", "no-new-privileges:true"} for v in host.get("SecurityOpt", []))
            or config.get("User") != "0:0" or config.get("Entrypoint") != expected["Entrypoint"]
            or config.get("Cmd") != expected["Cmd"] or config.get("Env") != expected["Env"]):
        raise ExtensionSandboxUnavailable("沙箱隔离条件未生效，拒绝上传程序")
    if any(m.get("Type") in {"bind", "volume"} for m in actual.get("Mounts", [])):
        raise ExtensionSandboxUnavailable("沙箱出现额外挂载，拒绝运行")


class ExtensionSandboxRunner:
    def __init__(self, config: SandboxConfig):
        self.config = config
        self._busy = False

    async def reap(self, docker):
        from aiodocker.exceptions import DockerError
        for container in await docker.containers.list(all=True, filters={"label": [LABEL + "=v1"]}):
            info = await container.show()
            if float(info["Config"]["Labels"].get("io.globex.expires", "0")) <= time.time():
                try:
                    await container.delete(force=True, v=True)
                except DockerError as exc:
                    if exc.status != 404:
                        raise

    async def run(self, files: dict[str, bytes], entrypoint: str, input_data: dict, *, timeout=TIMEOUT):
        if not self.config.enabled:
            raise ExtensionSandboxUnavailable("沙箱未配置，拒绝执行")
        if self._busy:
            raise SandboxLimitExceeded("已有沙箱任务运行，请稍后重试")
        encoded = json.dumps(input_data, ensure_ascii=False, allow_nan=False).encode()
        if len(encoded) > MAX_INPUT or not isinstance(input_data, dict):
            raise ValueError("脚本输入必须为不超过 16 KiB 的 JSON 对象")
        if entrypoint not in files or not entrypoint.endswith(".py"):
            raise ValueError("脚本入口不在已校验包中")
        if len(files) > 500 or sum(len(v) for v in files.values()) > 50 * 1024 * 1024:
            raise ValueError("脚本文件数量或大小超限")
        # 双重防护：这个基础设施接口也不能接收宿主路径或 tar 链接。
        if any(not n or n.startswith("/") or "\\" in n or ":" in n or any(p in {"", ".", ".."} for p in n.split("/")) for n in files):
            raise ValueError("包路径无效")
        from aiodocker import Docker
        from aiodocker.exceptions import DockerError
        self._busy = True
        docker, container, cleaned = None, None, False
        run_id = uuid.uuid4().hex
        name = "globex-ext-" + run_id
        started = time.monotonic()
        result = {"run_id": run_id, "status": "failed", "exit_code": None, "stdout": "", "stderr": "",
                  "isolation": "docker-container", "image": self.config.image, "cleanup_verified": False}
        try:
            docker = Docker(url="unix://" + self.config.socket, timeout=aiohttp.ClientTimeout(total=30))
            async with asyncio.timeout(60):
                await self.reap(docker)
                spec = container_spec(self.config, run_id)
                container = await docker.containers.create(spec, name=name)
                await container.start()
                verify_container(await container.show(), spec)
                # 所有 tar 都在内存生成，只经 Docker API 写入独立 tmpfs，无宿主解包。
                buffer = io.BytesIO()
                with tarfile.open(fileobj=buffer, mode="w") as archive:
                    for path, value in {**{"package/" + n: v for n, v in files.items()}, "input.json": encoded}.items():
                        member = tarfile.TarInfo(path)
                        member.size, member.mode = len(value), 0o444
                        archive.addfile(member, io.BytesIO(value))
                backend = BoundedDockerBackend(container, "/workspace/package")
                await backend.upload_archive(buffer.getvalue())
                try:
                    execution = await backend.exec_shell(["/usr/local/bin/python", "-I", "-B", "/workspace/package/" + entrypoint, "/workspace/input.json"], timeout=timeout)
                    result.update(exit_code=execution.exit_code, stdout=execution.stdout.decode("utf-8", "replace"), stderr=execution.stderr.decode("utf-8", "replace"),
                                  status="completed" if execution.exit_code == 0 else "failed")
                except TimeoutError:
                    result.update(status="timed_out", stderr="脚本执行超时，已终止")
                except SandboxLimitExceeded as exc:
                    result.update(status="output_limit", stderr=str(exc))
        except asyncio.CancelledError:
            raise
        except (DockerError, aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise ExtensionSandboxUnavailable("沙箱执行服务异常，已拒绝继续执行") from exc
        finally:
            try:
                if docker:
                    # 按预分配名称删除，覆盖 create 请求成功但响应丢失的情形。
                    async def destroy():
                        try:
                            target = container or docker.containers.container(name)
                            await target.delete(force=True, v=True)
                        except DockerError as exc:
                            if exc.status != 404:
                                raise
                        try:
                            await docker.containers.get(name)
                        except DockerError as exc:
                            if exc.status == 404:
                                return True
                            raise
                        return False
                    try:
                        cleaned = await asyncio.shield(asyncio.wait_for(destroy(), 15))
                    except (DockerError, aiohttp.ClientError, TimeoutError, OSError) as exc:
                        raise ExtensionSandboxUnavailable("沙箱销毁暂未确认；寿命计时器与回收器将继续清理，未交付输出") from exc
            finally:
                if docker:
                    await docker.close()
                self._busy = False
            if docker and not cleaned:
                raise ExtensionSandboxUnavailable("沙箱销毁未确认，请检查容器服务；未交付脚本输出")
        result.update(cleanup_verified=cleaned, elapsed_ms=round((time.monotonic() - started) * 1000))
        return result


async def execute_uploaded_extension(files, entrypoint=None, input_data=None, *, config=None):
    if not isinstance(files, dict) or not entrypoint or config is None:
        raise ExtensionSandboxUnavailable("仅允许校验后的包文件与已声明入口，禁止任意命令")
    return await ExtensionSandboxRunner(config).run(files, entrypoint, input_data or {})
