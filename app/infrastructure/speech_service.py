"""本地 ASR 的固定端点与受限转发，绝不切换到外部付费识别。"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import math
import os
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

import httpx
from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect

from app.infrastructure.speech_limits import (
    MESSAGES, MemorySpeechLimits, RedisSpeechLimits, SpeechError, SpeechTicket,
)


def is_loopback(host: str | None) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return False


def origin_value(value: str | None) -> str | None:
    """只接受浏览器 Origin 的 scheme/host/port 形式，不信任请求 Host 推导白名单。"""
    if not value or len(value) > 512:
        return None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
                or parsed.password or parsed.path or parsed.query or parsed.fragment):
            return None
        _ = parsed.port
        return f"{parsed.scheme}://{parsed.netloc.lower()}"
    except ValueError:
        return None


@dataclass(frozen=True)
class SpeechSettings:
    enabled: bool = False
    internal_endpoint: str = "http://127.0.0.1:18086"
    internal_token: str = field(default="", repr=False)
    allowed_origins: tuple[str, ...] | None = None
    max_duration_seconds: int = 120
    daily_seconds: int = 600
    max_concurrent: int = 1
    ticket_ttl_seconds: float = 30
    auth_timeout_seconds: float = 5
    ready_timeout_seconds: float = 10
    final_timeout_seconds: float = 5
    idle_timeout_seconds: float = 15
    io_timeout_seconds: float = 3

    def __post_init__(self) -> None:
        parsed = urlsplit(self.internal_endpoint)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
                or parsed.password or parsed.query or parsed.fragment or parsed.path not in {"", "/"}):
            raise ValueError("ASR_INTERNAL_ENDPOINT 必须为不含凭据和路径的固定内部 HTTP 地址")
        try:
            _ = parsed.port
            address = ipaddress.ip_address(parsed.hostname) if parsed.hostname != "localhost" else None
        except ValueError as error:
            raise ValueError("ASR 内部端点只允许 localhost 或固定内网 IP") from error
        if not is_loopback(parsed.hostname):
            allowed = address is not None and any(address in network for network in (
                ipaddress.ip_network("10.0.0.0/8"), ipaddress.ip_network("172.16.0.0/12"),
                ipaddress.ip_network("192.168.0.0/16"), ipaddress.ip_network("fc00::/7"),
            ) if address.version == network.version)
            if not allowed or parsed.scheme != "https" or not self.internal_token:
                raise ValueError("非 loopback ASR 端点必须为固定内网 IP、HTTPS 并配置服务认证")
        if (not 1 <= self.max_duration_seconds <= 120 or not 1 <= self.daily_seconds <= 86400
                or not 1 <= self.max_concurrent <= 32):
            raise ValueError("ASR 时长或并发配置超出允许范围")
        if any(not math.isfinite(value) or value <= 0 or value > 60 for value in (
            self.ticket_ttl_seconds, self.auth_timeout_seconds, self.ready_timeout_seconds,
            self.final_timeout_seconds, self.idle_timeout_seconds, self.io_timeout_seconds,
        )):
            raise ValueError("ASR 超时必须在 0 至 60 秒之间")
        if any(ord(c) < 32 or ord(c) == 127 for c in self.internal_token):
            raise ValueError("ASR 服务认证格式不合法")
        if self.allowed_origins is not None and any(origin_value(item) is None for item in self.allowed_origins):
            raise ValueError("ASR_ALLOWED_ORIGINS 必须为明确的 HTTP/HTTPS Origin，不能使用通配符")

    @classmethod
    def from_env(cls) -> "SpeechSettings":
        return cls(enabled=os.getenv("ASR_ENABLED", "false").lower() in {"true", "1", "yes"},
            internal_endpoint=os.getenv("ASR_INTERNAL_ENDPOINT", "http://127.0.0.1:18086").rstrip("/"),
            internal_token=os.getenv("ASR_INTERNAL_TOKEN", ""),
            allowed_origins=tuple(item.strip() for item in os.environ["ASR_ALLOWED_ORIGINS"].split(",")
                if item.strip()) if "ASR_ALLOWED_ORIGINS" in os.environ else None,
            max_duration_seconds=int(os.getenv("ASR_MAX_DURATION_SECONDS", "120")),
            daily_seconds=int(os.getenv("ASR_DAILY_SECONDS_PER_BUYER", "600")),
            max_concurrent=int(os.getenv("ASR_MAX_CONCURRENT", "1")),
            final_timeout_seconds=float(os.getenv("ASR_FINAL_TIMEOUT_SECONDS", "5")))

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": "Bearer " + self.internal_token} if self.internal_token else {}

    @property
    def stream_url(self) -> str:
        p = urlsplit(self.internal_endpoint)
        return urlunsplit(("wss" if p.scheme == "https" else "ws", p.netloc, "/stream", "", ""))


class SpeechService:
    def __init__(self, settings: SpeechSettings, redis_getter: Callable[[], Any], *,
                 worker_connect: Callable | None = None):
        self.settings, self.redis_getter = settings, redis_getter
        self._worker_connect = worker_connect
        self._memory = MemorySpeechLimits(daily_seconds=settings.daily_seconds,
            max_concurrent=settings.max_concurrent, ticket_ttl=settings.ticket_ttl_seconds)
        self._redis: RedisSpeechLimits | None = None
        self._active: set[asyncio.Task] = set()

    def limits(self, *, strict: bool):
        try:
            client = self.redis_getter()
        except Exception as error:
            raise SpeechError("QUOTA_UNAVAILABLE") from error
        if client is not None:
            if self._redis is None or self._redis.client is not client:
                self._redis = RedisSpeechLimits(client, daily_seconds=self.settings.daily_seconds,
                    max_concurrent=self.settings.max_concurrent, ticket_ttl=self.settings.ticket_ttl_seconds)
            return self._redis
        if strict:
            raise SpeechError("QUOTA_UNAVAILABLE")
        return self._memory

    async def worker_ready(self) -> bool:
        if not self.settings.enabled:
            return False
        try:
            async with httpx.AsyncClient(timeout=1.5, trust_env=False, follow_redirects=False) as client:
                response = await client.get(self.settings.internal_endpoint + "/health", headers=self.settings.headers)
                if response.status_code != 200 or len(response.content) > 8192:
                    return False
                payload = response.json()
                return isinstance(payload, dict) and payload.get("ready") is True and payload.get("sample_rate") == 16000
        except (httpx.HTTPError, ValueError):
            return False

    def connect_worker(self):
        if self._worker_connect:
            return self._worker_connect()
        from websockets.asyncio.client import connect
        return connect(self.settings.stream_url, additional_headers=self.settings.headers,
            open_timeout=self.settings.ready_timeout_seconds, close_timeout=1,
            max_size=32768, max_queue=4, write_limit=32768, ping_interval=10, ping_timeout=10,
            proxy=None)

    async def close(self) -> None:
        active = tuple(self._active)
        for task in active:
            task.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)

    async def serve(self, websocket: WebSocket, ticket: SpeechTicket, limits: Any) -> None:
        task = asyncio.current_task()
        if task:
            self._active.add(task)
        lease = None
        audio_bytes = 0
        seq = 0
        settings = self.settings
        finished = asyncio.Event()
        children: list[asyncio.Task] = []
        first_packet: asyncio.Task | None = None
        terminal_event: dict | None = None
        ready_sent = False

        async def emit(event: dict) -> None:
            nonlocal seq
            seq += 1
            await asyncio.wait_for(websocket.send_json({**event,
                "recording_id": ticket.recording_id, "seq": seq}), settings.io_timeout_seconds)

        try:
            lease = await limits.acquire(ticket, settings.max_duration_seconds,
                settings.max_duration_seconds + settings.ready_timeout_seconds + settings.final_timeout_seconds + 10)
            async with AsyncExitStack() as worker_stack:
                async def prepare_worker():
                    worker = await worker_stack.enter_async_context(self.connect_worker())
                    await worker.send(json.dumps({"type": "start", "recording_id": ticket.recording_id,
                        "sample_rate": 16000, "format": "pcm_s16le", "max_duration_seconds": lease.seconds}))
                    return worker, self._worker_event(await worker.recv())

                startup = asyncio.create_task(asyncio.wait_for(prepare_worker(), settings.ready_timeout_seconds))
                first_packet = asyncio.create_task(websocket.receive())
                children = [startup, first_packet]
                try:
                    done, _ = await asyncio.wait(children, return_when=asyncio.FIRST_COMPLETED)
                    if first_packet in done:
                        packet = first_packet.result()
                        if packet["type"] == "websocket.disconnect":
                            return
                        if self._client_control(packet.get("text")) == "cancel":
                            return
                        raise SpeechError("PROTOCOL_INVALID", 422)
                    worker, event = startup.result()
                finally:
                    # 连接或模型预热阶段也响应取消，先终止建连再关闭上下文，避免遗留连接。
                    if not startup.done():
                        startup.cancel()
                    await asyncio.gather(startup, return_exceptions=True)
                if event.get("type") == "error":
                    raise SpeechError(event.get("code", "ASR_UNAVAILABLE"))
                if event.get("type") != "ready" or event.get("recording_id", ticket.recording_id) != ticket.recording_id:
                    raise SpeechError("ASR_NOT_READY")
                await emit({"type": "ready", "max_duration_seconds": lease.seconds,
                            "sample_rate": 16000, "format": "pcm_s16le"})
                ready_sent = True

                async def forward_audio() -> str:
                    nonlocal audio_bytes
                    pending_packet = first_packet
                    while True:
                        # 复用等待 ready 时已挂起的 receive，避免取消时丢掉首帧。
                        if pending_packet is not None:
                            packet = await asyncio.wait_for(pending_packet, settings.idle_timeout_seconds)
                            pending_packet = None
                        else:
                            packet = await asyncio.wait_for(websocket.receive(), settings.idle_timeout_seconds)
                        if packet["type"] == "websocket.disconnect":
                            return "disconnected"
                        data = packet.get("bytes")
                        if data is not None:
                            if finished.is_set() or not data or len(data) > 32768 or len(data) % 2:
                                raise SpeechError("AUDIO_INVALID", 422)
                            if audio_bytes + len(data) > lease.seconds * 32000:
                                raise SpeechError("AUDIO_LIMIT", 422)
                            # 向上游发送失败也保守计入已接收音频，避免反复中断绕开限额。
                            audio_bytes += len(data)
                            await asyncio.wait_for(worker.send(data), settings.io_timeout_seconds)
                            continue
                        control = self._client_control(packet.get("text"))
                        if control == "cancel":
                            with suppress(Exception):
                                await asyncio.wait_for(worker.send('{"type":"cancel"}'), 1)
                            return "cancelled"
                        if finished.is_set():
                            raise SpeechError("PROTOCOL_INVALID", 422)
                        finished.set()
                        await asyncio.wait_for(worker.send('{"type":"finish"}'), settings.io_timeout_seconds)

                async def forward_text() -> str:
                    nonlocal terminal_event
                    revisions: dict[str, tuple[int, str, bool]] = {}
                    while True:
                        event = self._worker_event(await worker.recv())
                        kind = event.get("type")
                        if event.get("recording_id", ticket.recording_id) != ticket.recording_id:
                            raise SpeechError("ASR_UNAVAILABLE")
                        if kind == "error":
                            raise SpeechError(event.get("code", "ASR_UNAVAILABLE"))
                        if kind in {"partial", "final"}:
                            segment, revision, text = event.get("segment_id"), event.get("revision"), event.get("text")
                            if (not isinstance(segment, str) or not 1 <= len(segment) <= 64
                                    or type(revision) is not int or not 0 <= revision <= 100000
                                    or not isinstance(text, str) or len(text) > 8000):
                                raise SpeechError("ASR_UNAVAILABLE")
                            previous = revisions.get(segment)
                            if previous and revision <= previous[0]:
                                continue
                            if previous and previous[2]:
                                raise SpeechError("ASR_UNAVAILABLE")
                            revisions[segment] = (revision, text, kind == "final")
                            if len(revisions) > 64 or sum(len(item[1]) for item in revisions.values()) > 8000:
                                raise SpeechError("ASR_UNAVAILABLE")
                            await emit({"type": kind, "segment_id": segment, "revision": revision, "text": text})
                        elif kind == "completed":
                            if not finished.is_set() or not revisions or not all(item[2] for item in revisions.values()):
                                raise SpeechError("ASR_UNAVAILABLE")
                            terminal_event = {"type": "completed", "audio_seconds": audio_bytes / 32000}
                            return "completed"
                        else:
                            raise SpeechError("ASR_UNAVAILABLE")

                async def heartbeat() -> None:
                    while True:
                        await asyncio.sleep(5)
                        await limits.renew(lease)

                async def final_deadline() -> None:
                    await finished.wait()
                    await asyncio.sleep(settings.final_timeout_seconds)
                    raise SpeechError("FINALIZE_TIMEOUT")

                async def absolute_deadline() -> None:
                    await asyncio.sleep(lease.seconds + settings.final_timeout_seconds + 2)
                    raise SpeechError("AUDIO_LIMIT", 422)

                children = [asyncio.create_task(coroutine) for coroutine in (
                    forward_audio(), forward_text(), heartbeat(), final_deadline(), absolute_deadline())]
                done, _ = await asyncio.wait(children, return_when=asyncio.FIRST_COMPLETED)
                for item in done:
                    # 正常完成、取消或断开都退出；异常进入统一脱敏分支。
                    item.result()
                for item in children:
                    item.cancel()
                await asyncio.gather(*children, return_exceptions=True)
                children.clear()
        except asyncio.CancelledError:
            raise
        except SpeechError as error:
            terminal_event = {"type": "error", "code": error.code, "message": str(error)}
        except WebSocketDisconnect:
            # 断开连接不能伪装成 completed，也无需输出买家音频或网络异常细节。
            pass
        except Exception as error:
            code = "FINALIZE_TIMEOUT" if finished.is_set() and isinstance(error, TimeoutError) else (
                ("AUDIO_IDLE" if ready_sent else "ASR_NOT_READY") if isinstance(error, TimeoutError) else "ASR_UNAVAILABLE")
            terminal_event = {"type": "error", "code": code, "message": MESSAGES[code]}
        finally:
            if first_packet is not None and first_packet not in children:
                children.append(first_packet)
            for item in children:
                item.cancel()
            if children:
                await asyncio.gather(*children, return_exceptions=True)
            if lease:
                with suppress(Exception):
                    await asyncio.shield(limits.release(lease, audio_bytes))
            if task:
                self._active.discard(task)
            # 用户看到终态后可以立即再录；必须先清理模型连接与租约。
            if terminal_event:
                with suppress(Exception):
                    await emit(terminal_event)
            with suppress(Exception):
                await websocket.close(code=1000)

    @staticmethod
    def _worker_event(raw: Any) -> dict:
        if not isinstance(raw, str) or len(raw) > 32768:
            raise SpeechError("ASR_UNAVAILABLE")
        try:
            data = json.loads(raw)
        except ValueError as error:
            raise SpeechError("ASR_UNAVAILABLE") from error
        if not isinstance(data, dict):
            raise SpeechError("ASR_UNAVAILABLE")
        if data.get("type") == "error":
            code = data.get("code")
            # 内部服务的忙碌/失联语义映射到公开协议，不透传内部错误正文。
            mapping = {"WORKER_BUSY": "ASR_BUSY", "UPSTREAM_UNAVAILABLE": "ASR_UNAVAILABLE",
                "AUDIO_INVALID": "AUDIO_INVALID", "FINALIZE_TIMEOUT": "FINALIZE_TIMEOUT"}
            data["code"] = mapping.get(code, "ASR_UNAVAILABLE") if isinstance(code, str) else "ASR_UNAVAILABLE"
        return data

    @staticmethod
    def _client_control(raw: Any) -> str:
        if not isinstance(raw, str) or len(raw.encode()) > 1024:
            raise SpeechError("PROTOCOL_INVALID", 422)
        try:
            data = json.loads(raw)
        except ValueError as error:
            raise SpeechError("PROTOCOL_INVALID", 422) from error
        if not isinstance(data, dict) or set(data) != {"type"} or data["type"] not in {"finish", "cancel"}:
            raise SpeechError("PROTOCOL_INVALID", 422)
        return data["type"]
