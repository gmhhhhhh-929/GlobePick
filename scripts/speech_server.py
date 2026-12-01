"""本机 Paraformer 在线服务；模型子进程单路常驻，可终止超时推理。"""
from __future__ import annotations

import argparse
import asyncio
import base64
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import sys
import time

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect

try:
    from speech_runtime.model_files import COMMIT, MODEL, REVISION, verify_model
except ModuleNotFoundError:
    from scripts.speech_runtime.model_files import COMMIT, MODEL, REVISION, verify_model

SAMPLE_RATE = 16000
BYTES_SECOND = SAMPLE_RATE * 2
CHUNK_BYTES = 9600 * 2


@dataclass
class Config:
    model_dir: Path
    revision: str = REVISION
    device: str = "cpu"
    token: str = ""
    max_seconds: int = 120
    idle_seconds: float = 15
    infer_timeout: float = 5
    load_timeout: float = 180
    threads: int = 1

    @classmethod
    def from_env(cls):
        return cls(
            model_dir=Path(os.getenv("ASR_MODEL_DIR", str(Path.home() / ".cache/globex/asr/paraformer-zh-streaming"))).expanduser().resolve(),
            revision=os.getenv("ASR_MODEL_REVISION", REVISION),
            device=os.getenv("ASR_DEVICE", "cpu"),
            token=os.getenv("ASR_INTERNAL_TOKEN", ""),
            threads=max(1, min(16, int(os.getenv("ASR_CPU_THREADS", "1")))),
        )


class WorkerError(RuntimeError):
    pass


class ModelProcess:
    def __init__(self, config: Config, command: list[str] | None = None):
        self.config = config
        self.command = command
        self.process = None
        self._ready = False
        self.lock = asyncio.Lock()
        self.recovery = None
        self.closed = False

    @property
    def ready(self):
        return self._ready and self.process is not None and self.process.returncode is None

    @ready.setter
    def ready(self, value):
        self._ready = value

    async def start(self):
        async with self.lock:
            if self.closed or self.ready:
                return
            # 固定权重进程不继承业务密钥、代理或 Python 注入配置。
            env = {key: os.environ[key] for key in ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "SYSTEMROOT") if key in os.environ}
            env.update({"PYTHONUTF8": "1", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"})
            for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS"):
                env[key] = str(self.config.threads)
            command = self.command or [sys.executable, "-u", str(Path(__file__).resolve()), "--worker", "--model-dir", str(self.config.model_dir), "--revision", self.config.revision, "--device", self.config.device, "--threads", str(self.config.threads)]
            self.process = await asyncio.create_subprocess_exec(*command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=env, limit=65536)
            try:
                async with asyncio.timeout(self.config.load_timeout):
                    response = json.loads(await self.process.stdout.readline())
                if response.get("type") != "loaded":
                    raise WorkerError("模型加载失败")
                self.ready = True
            except BaseException:
                await self._kill()
                raise

    async def _kill(self):
        self.ready = False
        process, self.process = self.process, None
        if process:
            if process.returncode is None:
                process.kill()
            await process.wait()

    async def call(self, request: dict):
        async with self.lock:
            if not self.ready or not self.process or self.process.returncode is not None:
                raise WorkerError("模型尚未就绪")
            try:
                async with asyncio.timeout(self.config.infer_timeout):
                    self.process.stdin.write((json.dumps(request, separators=(",", ":")) + "\n").encode())
                    await self.process.stdin.drain()
                    response = json.loads(await self.process.stdout.readline())
                    if response.get("type") == "error":
                        raise WorkerError("模型识别失败")
                    return response
            except BaseException:
                # 取消协程不能取消 PyTorch；杀掉隔离进程后才允许下一路请求。
                await self._kill()
                if not self.closed:
                    self.recovery = asyncio.create_task(self._recover())
                raise

    async def _recover(self):
        try:
            await self.start()
        except Exception:
            self.ready = False

    async def close(self):
        self.closed = True
        if self.recovery:
            self.recovery.cancel()
            with suppress(asyncio.CancelledError):
                await self.recovery
        async with self.lock:
            await self._kill()

    async def reset(self):
        return await self.call({"type": "reset"})

    async def infer(self, pcm: bytes, final: bool):
        return await self.call({"type": "infer", "pcm": base64.b64encode(pcm).decode(), "final": final})


def create_app(config: Config, model=None):
    model = model or ModelProcess(config)
    state = {"busy": False}

    @asynccontextmanager
    async def lifespan(app):
        await model.start()
        yield
        await model.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)

    def authorized(connection):
        if connection.headers.get("origin"):
            return False
        if config.token:
            return hmac.compare_digest(connection.headers.get("authorization", ""), "Bearer " + config.token)
        # 无内部密钥仅允许本机后端访问，禁止浏览器直接调用。
        try:
            return ipaddress.ip_address(connection.client.host).is_loopback
        except (ValueError, AttributeError):
            return False

    @app.get("/health")
    async def health(request: Request):
        if not authorized(request):
            raise HTTPException(401, "仅允许内部服务访问")
        return {"ready": model.ready, "model": MODEL, "revision": config.revision, "backend": "funasr-" + config.device, "sample_rate": SAMPLE_RATE, "busy": state["busy"]}

    @app.websocket("/stream")
    async def stream(socket: WebSocket):
        if not authorized(socket):
            await socket.close(code=4401)
            return
        await socket.accept()
        recording_id, sequence = "", 0
        claimed = False
        reader = processor = None

        async def emit(kind, **fields):
            nonlocal sequence
            sequence += 1
            await socket.send_json({"type": kind, "recording_id": recording_id, "seq": sequence, **fields})

        async def fail(code, message):
            with suppress(WebSocketDisconnect, RuntimeError):
                await emit("error", code=code, message=message)

        try:
            async with asyncio.timeout(5):
                start = await socket.receive()
            raw = start.get("text", "")
            if len(raw) > 4096:
                raise ValueError("首帧过大")
            first = json.loads(raw)
            if not isinstance(first, dict):
                raise ValueError("首帧格式无效")
            recording_id = first.get("recording_id", "")
            seconds = first.get("max_duration_seconds", config.max_seconds)
            if first.get("type") != "start" or not isinstance(recording_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", recording_id) or first.get("sample_rate") != SAMPLE_RATE or first.get("format") != "pcm_s16le" or isinstance(seconds, bool) or not isinstance(seconds, int) or not 1 <= seconds <= config.max_seconds:
                raise ValueError("录音参数无效")
            if state["busy"]:
                await fail("WORKER_BUSY", "本地语音正在处理另一条录音")
                return
            if not model.ready:
                await fail("UPSTREAM_UNAVAILABLE", "本地语音模型正在准备")
                return
            state["busy"] = claimed = True
            await model.reset()
            await emit("ready", sample_rate=SAMPLE_RATE)
            queue = asyncio.Queue(maxsize=20)
            cancelled = asyncio.Event()
            total = 0
            deadline = time.monotonic() + seconds + 5

            async def receive_audio():
                nonlocal total
                finished = False
                try:
                    while True:
                        timeout = min(config.idle_seconds, max(.01, deadline - time.monotonic()))
                        async with asyncio.timeout(timeout):
                            message = await socket.receive()
                        if message["type"] == "websocket.disconnect":
                            cancelled.set()
                            return
                        frame = message.get("bytes")
                        if frame is not None:
                            if finished or not frame or len(frame) % 2 or len(frame) > 32768:
                                raise ValueError("音频帧无效")
                            total += len(frame)
                            if total > seconds * BYTES_SECOND:
                                raise ValueError("音频超过时长限制")
                            queue.put_nowait(frame)
                        else:
                            text = message.get("text", "")
                            if len(text) > 4096:
                                raise ValueError("控制帧过大")
                            control = json.loads(text)
                            if not isinstance(control, dict):
                                raise ValueError("控制帧无效")
                            if control.get("type") == "cancel":
                                cancelled.set()
                                return
                            if control.get("type") != "finish" or finished:
                                raise ValueError("控制帧无效")
                            finished = True
                            queue.put_nowait(None)
                            # 收尾期间继续观察取消/断开，不能让已断连请求占着模型。
                except BaseException:
                    cancelled.set()
                    raise

            async def transcribe():
                pending, revision = bytearray(), 0
                inference_seconds = 0.0
                while True:
                    frame = await queue.get()
                    if frame is None:
                        # 没有采到音频时不让模型猜文字，仍返回明确的空 final。
                        result = await model.infer(bytes(pending), True) if total else {"text": ""}
                        inference_seconds += result.get("inference_seconds", 0)
                        revision += 1
                        await emit("final", segment_id="0", revision=revision, text=result["text"])
                        await model.reset()
                        await emit("completed", audio_seconds=round(total / BYTES_SECOND, 4), inference_seconds=round(inference_seconds, 4))
                        return
                    pending.extend(frame)
                    while len(pending) >= CHUNK_BYTES:
                        chunk = bytes(pending[:CHUNK_BYTES])
                        del pending[:CHUNK_BYTES]
                        result = await model.infer(chunk, False)
                        inference_seconds += result.get("inference_seconds", 0)
                        revision += 1
                        if result["text"]:
                            await emit("partial", segment_id="0", revision=revision, text=result["text"])

            reader = asyncio.create_task(receive_audio())
            processor = asyncio.create_task(transcribe())
            cancel_waiter = asyncio.create_task(cancelled.wait())
            try:
                done, _ = await asyncio.wait({processor, cancel_waiter}, return_when=asyncio.FIRST_COMPLETED)
                if cancel_waiter in done and cancelled.is_set():
                    processor.cancel()
                    with suppress(asyncio.CancelledError):
                        await processor
                    await reader  # 验证错误继续交给外层处理。
                    if model.ready:
                        await model.reset()
                    return
                await processor
                reader.cancel()
                with suppress(asyncio.CancelledError):
                    await reader
            finally:
                cancel_waiter.cancel()
                with suppress(asyncio.CancelledError):
                    await cancel_waiter
        except (ValueError, json.JSONDecodeError, asyncio.QueueFull):
            await fail("AUDIO_INVALID", "录音格式、长度或传输速度不符合限制")
        except TimeoutError:
            await fail("FINALIZE_TIMEOUT", "录音等待或识别超时，请重试")
        except (WorkerError, BrokenPipeError, ConnectionError):
            await fail("UPSTREAM_UNAVAILABLE", "本地语音暂不可用，请稍后重试")
        except WebSocketDisconnect:
            pass
        finally:
            for task in (reader, processor):
                if task:
                    task.cancel()
            for task in (reader, processor):
                if task:
                    with suppress(asyncio.CancelledError, Exception):
                        await task
            if claimed:
                if model.ready:
                    with suppress(Exception):
                        await model.reset()
                state["busy"] = False
            with suppress(RuntimeError, WebSocketDisconnect):
                await socket.close()

    return app


def worker(args):
    # 只在专用子进程导入模型；第三方 stdout/stderr 不泄露识别文本或破坏协议。
    output = os.fdopen(os.dup(sys.stdout.fileno()), "w", buffering=1)
    with open(os.devnull, "w") as sink:
        os.dup2(sink.fileno(), 1)
        os.dup2(sink.fileno(), 2)
        verify_model(args.model_dir, args.revision)
        import numpy as np
        from funasr import AutoModel

        model = AutoModel(model=str(args.model_dir), device=args.device, ncpu=args.threads, disable_update=True, disable_pbar=True, trust_remote_code=False)
        cache, transcript = {}, ""
        # 预热独立 cache，不把预热音频混入买家录音。
        model.generate(input=np.zeros(9600, dtype=np.float32), cache={}, is_final=True, chunk_size=[0, 10, 5], encoder_chunk_look_back=4, decoder_chunk_look_back=1)
        output.write(json.dumps({"type": "loaded"}) + "\n")
        for line in sys.stdin:
            try:
                command = json.loads(line)
                if command["type"] == "reset":
                    cache, transcript = {}, ""
                    result = {"type": "reset"}
                else:
                    raw = base64.b64decode(command["pcm"], validate=True)
                    samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
                    # 精确整块结束时仍送一个采样点来冲刷缓存，不能漏掉最后一个词。
                    if not len(samples):
                        samples = np.zeros(1, dtype=np.float32)
                    started = time.perf_counter()
                    response = model.generate(input=samples, cache=cache, is_final=command["final"], chunk_size=[0, 10, 5], encoder_chunk_look_back=4, decoder_chunk_look_back=1)
                    text = "".join(item.get("text", "") for item in response)
                    transcript += text
                    if len(transcript) > 16000:
                        raise ValueError("识别输出过长")
                    result = {"type": "result", "text": transcript, "inference_seconds": time.perf_counter() - started}
                output.write(json.dumps(result, ensure_ascii=False) + "\n")
            except Exception:
                output.write(json.dumps({"type": "error"}) + "\n")
                return


if __name__ == "__main__":
    defaults = Config.from_env()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--model-dir", type=Path, default=defaults.model_dir)
    parser.add_argument("--revision", default=defaults.revision)
    parser.add_argument("--device", choices=["cpu", "mps"], default=defaults.device)
    parser.add_argument("--threads", type=int, default=defaults.threads)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18086)
    args = parser.parse_args()
    if args.worker:
        worker(args)
    else:
        if not ipaddress.ip_address(args.host).is_loopback and not defaults.token:
            parser.error("非 loopback 地址必须配置 ASR_INTERNAL_TOKEN 并限制网络访问")
        import uvicorn
        defaults.model_dir, defaults.device, defaults.revision, defaults.threads = args.model_dir, args.device, args.revision, args.threads
        uvicorn.run(create_app(defaults), host=args.host, port=args.port, access_log=False, ws_max_size=32768, ws_max_queue=20)
