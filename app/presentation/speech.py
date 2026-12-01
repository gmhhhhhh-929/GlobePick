"""听写通道独立于 Agent 对话流；只把受限 PCM 转发到固定本地 ASR。"""
from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from typing import Any, Callable
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from starlette.websockets import WebSocketDisconnect

from app.infrastructure.speech_limits import SpeechError, new_ticket
from app.infrastructure.speech_service import SpeechService, SpeechSettings, is_loopback, origin_value
from app.presentation.identity import identity_policy, require_buyer, require_session


class SpeechSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    session_id: str | None = Field(default=None, min_length=1, max_length=200)
    draft_id: str | None = Field(default=None, min_length=1, max_length=200)

    @model_validator(mode="after")
    def exactly_one_target(self):
        if bool(self.session_id) == bool(self.draft_id):
            raise ValueError("必须指定已有会话或新草稿之一")
        for value in (self.session_id, self.draft_id):
            if value is not None and (not value.strip() or any(ord(c) < 32 for c in value)):
                raise ValueError("会话或草稿标识无效")
        return self


def register_speech_routes(api: FastAPI, get_container: Callable[[], Any] | None = None, *,
                           allowed_origins: list[str] | tuple[str, ...] = (),
                           service: SpeechService | None = None) -> SpeechService:
    """service 可单独注入以测试真实 ASR，不要求启动聊天模型或交易服务。"""
    if service is None:
        def redis_getter():
            container = get_container() if get_container else None
            return getattr(getattr(container, "cache", None), "client", None)
        service = SpeechService(SpeechSettings.from_env(), redis_getter)
    selected_origins = service.settings.allowed_origins
    raw_origins = selected_origins if selected_origins is not None else allowed_origins
    origins = frozenset(value for raw in raw_origins if (value := origin_value(raw.strip())))
    api.state.speech_service = service

    def check_scope(request: Request | WebSocket, *, require_origin: bool) -> str | None:
        raw = request.headers.get("origin")
        origin = origin_value(raw)
        if require_origin or raw is not None:
            if origin is None or origin not in origins:
                raise SpeechError("ORIGIN_DENIED", 403)
        if identity_policy(request).mode != "hmac":
            if not request.client or not is_loopback(request.client.host):
                raise SpeechError("AUTH_REQUIRED", 403)
            if origin and not is_loopback(urlsplit(origin).hostname):
                raise SpeechError("ORIGIN_DENIED", 403)
        return origin

    def enabled() -> None:
        if not service.settings.enabled:
            raise SpeechError("ASR_DISABLED", 503)

    @api.get("/commerce/speech/capabilities")
    async def capabilities(request: Request, buyer_id: str = Query(min_length=1, max_length=128)):
        await require_buyer(request, buyer_id)
        values = {"enabled": service.settings.enabled, "ready": False,
            "sample_rate": 16000, "format": "pcm_s16le",
            "max_duration_seconds": service.settings.max_duration_seconds}
        try:
            enabled()
            check_scope(request, require_origin=False)
            limits = service.limits(strict=identity_policy(request).mode == "hmac")
            values["quota_scope"] = limits.scope
            if not await limits.ready():
                raise SpeechError("QUOTA_UNAVAILABLE")
            values["ready"] = await service.worker_ready()
            if not values["ready"]:
                raise SpeechError("ASR_NOT_READY")
        except SpeechError as error:
            values["unavailable_reason"] = str(error)
            values["code"] = error.code
        return JSONResponse(values, headers={"Cache-Control": "no-store"})

    @api.post("/commerce/speech/sessions")
    async def create_session(request: Request, buyer_id: str = Query(min_length=1, max_length=128)):
        buyer = await require_buyer(request, buyer_id)
        try:
            enabled()
            origin = check_scope(request, require_origin=True)
            if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
                raise SpeechError("PROTOCOL_INVALID", 415)
            raw = bytearray()
            async with asyncio.timeout(service.settings.auth_timeout_seconds):
                async for chunk in request.stream():
                    if len(raw) + len(chunk) > 2048:
                        raise SpeechError("PROTOCOL_INVALID", 413)
                    raw.extend(chunk)
            try:
                body = SpeechSessionRequest.model_validate_json(bytes(raw))
            except ValidationError:
                # 不返回验证异常中的 input，避免将传错的 token 等字段反射到日志/UI。
                raise SpeechError("PROTOCOL_INVALID", 422) from None
            if body.session_id:
                await require_session(request, buyer, body.session_id)
            limits = service.limits(strict=identity_policy(request).mode == "hmac")
            if not await limits.ready():
                raise SpeechError("QUOTA_UNAVAILABLE")
            if not await service.worker_ready():
                raise SpeechError("ASR_NOT_READY")
            ticket = new_ticket(buyer, origin, session_id=body.session_id, draft_id=body.draft_id)
            token = await limits.issue(ticket)
            return JSONResponse({"ticket": token, "recording_id": ticket.recording_id,
                "stream_path": "/commerce/speech/stream", "expires_in": service.settings.ticket_ttl_seconds,
                "max_duration_seconds": service.settings.max_duration_seconds},
                headers={"Cache-Control": "no-store"})
        except SpeechError as error:
            raise HTTPException(error.status, {"code": error.code, "message": str(error)}) from None
        except TimeoutError:
            raise HTTPException(408, {"code": "AUTH_REQUIRED", "message": "语音连接请求超时"}) from None

    @api.websocket("/commerce/speech/stream")
    async def stream(websocket: WebSocket):
        accepted = False
        try:
            enabled()
            origin = check_scope(websocket, require_origin=True)
            protocols = websocket.scope.get("subprotocols", [])
            if protocols != ["globex-speech.v1"]:
                raise SpeechError("PROTOCOL_INVALID", 403)
            limits = service.limits(strict=identity_policy(websocket).mode == "hmac")
            await websocket.accept(subprotocol="globex-speech.v1")
            accepted = True
            packet = await asyncio.wait_for(websocket.receive(), service.settings.auth_timeout_seconds)
            raw = packet.get("text")
            if not isinstance(raw, str) or len(raw.encode()) > 2048:
                raise SpeechError("AUTH_REQUIRED", 401)
            try:
                data = json.loads(raw)
            except ValueError:
                raise SpeechError("AUTH_REQUIRED", 401) from None
            if (not isinstance(data, dict) or set(data) != {"type", "ticket"} or data.get("type") != "start"
                    or not isinstance(data.get("ticket"), str) or not 32 <= len(data["ticket"]) <= 128):
                raise SpeechError("AUTH_REQUIRED", 401)
            ticket = await limits.consume(data["ticket"])
            if ticket.origin != origin:
                raise SpeechError("ORIGIN_DENIED", 403)
            if ticket.session_id:
                # 票据签发到消费之间，会话归属可能变更，使用时再次检查。
                await require_session(websocket, ticket.buyer_id, ticket.session_id)
            await service.serve(websocket, ticket, limits)
        except (SpeechError, HTTPException, TimeoutError) as error:
            if isinstance(error, SpeechError):
                code, message = error.code, str(error)
            else:
                code, message = "AUTH_REQUIRED", "语音授权已失效，请重新开始"
            if accepted:
                with suppress(Exception):
                    await asyncio.wait_for(websocket.send_json({"type": "error", "code": code,
                        "message": message, "seq": 1}), service.settings.io_timeout_seconds)
            with suppress(Exception):
                await websocket.close(code=4403 if code == "ORIGIN_DENIED" else 4401)
        except (WebSocketDisconnect, RuntimeError):
            pass
    return service
