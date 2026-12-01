"""听写入口的身份、票据、边界与取消；不访问真实模型或买家数据。"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.domain.session.ports.session_store import SessionOwnerMismatch
from app.infrastructure.identity import IdentityPolicy
from app.infrastructure.speech_limits import MemorySpeechLimits, SpeechError, new_ticket
from app.infrastructure.speech_service import SpeechService, SpeechSettings
from app.presentation.speech import register_speech_routes


ORIGIN = "http://127.0.0.1:5178"


class Worker:
    """明确的协议桩：验证代理，不把桩输出当识别效果。"""

    def __init__(self, *, stalled=False, premature=False, ready_stalled=False,
                 connect_stalled=False, started_event=None, start_error=None):
        self.queue = asyncio.Queue()
        self.sent = []
        self.closed = False
        self.stalled, self.premature = stalled, premature
        self.ready_stalled, self.connect_stalled = ready_stalled, connect_stalled
        self.started_event = started_event
        self.start_error = start_error

    async def __aenter__(self):
        if self.connect_stalled:
            self.started_event.set()
            try:
                await asyncio.Event().wait()
            finally:
                self.closed = True
        return self

    async def __aexit__(self, *_):
        self.closed = True

    async def send(self, data):
        self.sent.append(data)
        if isinstance(data, bytes):
            if len([value for value in self.sent if isinstance(value, bytes)]) == 1:
                self.queue.put_nowait(json.dumps({"type": "partial", "segment_id": "0", "revision": 1,
                    "text": "测试输入"}))
            return
        event = json.loads(data)
        if event["type"] == "start":
            if self.started_event:
                self.started_event.set()
            if self.start_error is not None:
                self.queue.put_nowait(json.dumps({"type": "error", "code": self.start_error,
                    "message": "private worker diagnostic"}))
            elif not self.ready_stalled:
                self.queue.put_nowait('{"type":"ready"}')
        elif event["type"] == "finish" and not self.stalled:
            if not self.premature:
                self.queue.put_nowait(json.dumps({"type": "final", "segment_id": "0", "revision": 2,
                    "text": "测试输入。"}))
            self.queue.put_nowait('{"type":"completed","private_metadata":"not forwarded"}')

    async def recv(self):
        return await self.queue.get()


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.delenv("ASR_ALLOWED_ORIGINS", raising=False)
    workers = []
    flags = {}
    def connect():
        worker = Worker(**flags)
        workers.append(worker)
        return worker
    service = SpeechService(SpeechSettings(enabled=True, final_timeout_seconds=.08,
        auth_timeout_seconds=.08, max_duration_seconds=2), lambda: None, worker_connect=connect)
    service.worker_ready = AsyncMock(return_value=True)
    @asynccontextmanager
    async def lifespan(_):
        yield
        await service.close()
    app = FastAPI(lifespan=lifespan)
    app.state.identity_policy = IdentityPolicy()
    app.state.session_store = SimpleNamespace(assert_owner=AsyncMock())
    register_speech_routes(app, service=service, allowed_origins=[ORIGIN])
    with TestClient(app, client=("127.0.0.1", 42500), base_url="http://127.0.0.1") as client:
        yield SimpleNamespace(app=app, client=client, service=service, workers=workers, flags=flags)


def ticket(env, *, buyer="buyer-test", target=None, headers=None):
    return env.client.post("/commerce/speech/sessions", params={"buyer_id": buyer},
        json=target or {"draft_id": "new-draft"}, headers={"Origin": ORIGIN, **(headers or {})})


def connect(env, value, *, origin=ORIGIN):
    ws = env.client.websocket_connect("/commerce/speech/stream",
        subprotocols=["globex-speech.v1"], headers={"Origin": origin})
    return ws


def test_draft_ticket_is_no_store_single_use_and_bound_to_recording(setup):
    response = ticket(setup)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    setup.app.state.session_store.assert_owner.assert_not_awaited()
    with connect(setup, data) as ws:
        ws.send_json({"type": "start", "ticket": data["ticket"]})
        ready = ws.receive_json()
        assert ready["type"] == "ready" and ready["recording_id"] == data["recording_id"]
        ws.send_bytes(b"\x00\x00" * 1600)
        partial = ws.receive_json()
        assert partial["type"] == "partial" and partial["seq"] > ready["seq"]
        ws.send_json({"type": "finish"})
        final = ws.receive_json()
        completed = ws.receive_json()
        assert final["type"] == "final" and completed["type"] == "completed"
        assert completed["audio_seconds"] == .1
        assert "private_metadata" not in completed
    with connect(setup, data) as ws:
        ws.send_json({"type": "start", "ticket": data["ticket"]})
        assert ws.receive_json()["code"] == "AUTH_REQUIRED"
    assert len(setup.workers) == 1


def test_latest_ticket_invalidates_previous_without_starting_worker(setup):
    old, fresh = ticket(setup).json(), ticket(setup).json()
    with connect(setup, old) as ws:
        ws.send_json({"type": "start", "ticket": old["ticket"]})
        assert ws.receive_json()["code"] == "AUTH_REQUIRED"
    assert not setup.workers
    with connect(setup, fresh) as ws:
        ws.send_json({"type": "start", "ticket": fresh["ticket"]})
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "cancel"})


@pytest.mark.parametrize("origin", [None, "null", "http://evil.example", ORIGIN + "/path"])
def test_origin_rejected_before_issue_or_worker(setup, origin):
    headers = {} if origin is None else {"Origin": origin}
    assert setup.client.post("/commerce/speech/sessions?buyer_id=buyer-test",
        json={"draft_id": "draft"}, headers=headers).status_code == 403
    with pytest.raises(WebSocketDisconnect):
        with setup.client.websocket_connect("/commerce/speech/stream", headers=headers,
                subprotocols=["globex-speech.v1"]):
            pass
    assert not setup.workers


def test_session_owner_checked_before_ticket_and_again_when_consumed(setup):
    data = ticket(setup, target={"session_id": "session-test"}).json()
    store = setup.app.state.session_store
    store.assert_owner.assert_awaited_once()
    store.assert_owner.side_effect = SessionOwnerMismatch("会话不属于该买家")
    with connect(setup, data) as ws:
        ws.send_json({"type": "start", "ticket": data["ticket"]})
        assert ws.receive_json()["code"] == "AUTH_REQUIRED"
    assert not setup.workers
    assert ticket(setup, target={"session_id": "session-test"}).status_code == 403


def test_strict_identity_cannot_fall_back_to_process_memory(setup):
    policy = IdentityPolicy(mode="hmac", secret="speech-test-signing-material-not-production-123456")
    setup.app.state.identity_policy = policy
    assert ticket(setup).status_code == 401
    headers = {"Authorization": "Bearer " + policy.issue("buyer-test")}
    assert ticket(setup, buyer="another-buyer", headers=headers).status_code == 403
    response = ticket(setup, headers=headers)
    assert response.status_code == 503 and response.json()["detail"]["code"] == "QUOTA_UNAVAILABLE"
    setup.service.worker_ready.assert_not_awaited()


def test_remote_peer_cannot_use_demo_identity(setup):
    with TestClient(setup.app, client=("192.0.2.10", 42500)) as remote:
        response = remote.post("/commerce/speech/sessions?buyer_id=buyer-test",
            json={"draft_id": "draft"}, headers={"Origin": ORIGIN, "X-Forwarded-For": "127.0.0.1"})
        assert response.status_code == 403
    assert not setup.workers


def test_first_packet_timeout_and_invalid_shape_do_not_acquire_model(setup):
    with setup.client.websocket_connect("/commerce/speech/stream", subprotocols=["globex-speech.v1"],
            headers={"Origin": ORIGIN}) as ws:
        assert ws.receive_json()["code"] == "AUTH_REQUIRED"
    with setup.client.websocket_connect("/commerce/speech/stream", subprotocols=["globex-speech.v1"],
            headers={"Origin": ORIGIN}) as ws:
        ws.send_json({"type": "start", "ticket": "x" * 43, "model": "untrusted"})
        assert ws.receive_json()["code"] == "AUTH_REQUIRED"
    assert not setup.workers


@pytest.mark.parametrize("body", [{}, {"draft_id": "x", "session_id": "y"}, {"draft_id": "x", "api_key": "test"},
                                    {"draft_id": " "}, {"draft_id": 123}, {"draft_id": "x" * 2050}])
def test_bad_session_request_is_rejected_without_reflecting_input(setup, body):
    response = ticket(setup, target=body) if body else setup.client.post(
        "/commerce/speech/sessions?buyer_id=buyer-test", json=body, headers={"Origin": ORIGIN})
    assert response.status_code in {413, 422}
    assert "api_key" not in response.text and "2050" not in response.text
    assert not setup.workers


@pytest.mark.parametrize("audio", [b"x", b"\x00\x00" * 17000, b""])
def test_invalid_audio_never_forwarded_and_releases_lease(setup, audio):
    data = ticket(setup).json()
    with connect(setup, data) as ws:
        ws.send_json({"type": "start", "ticket": data["ticket"]})
        ws.receive_json()
        ws.send_bytes(audio)
        assert ws.receive_json()["code"] == "AUDIO_INVALID"
    assert not any(isinstance(value, bytes) for value in setup.workers[0].sent)
    assert setup.workers[0].closed
    assert not setup.service._memory._leases


def test_duration_cap_is_derived_from_audio_bytes(setup):
    data = ticket(setup).json()
    with connect(setup, data) as ws:
        ws.send_json({"type": "start", "ticket": data["ticket"]})
        ws.receive_json()
        ws.send_bytes(b"\x00\x00" * 16000)
        ws.receive_json()
        ws.send_bytes(b"\x00\x00" * 16000)
        ws.send_bytes(b"\x00\x00")
        assert ws.receive_json()["code"] == "AUDIO_LIMIT"
    assert len([value for value in setup.workers[0].sent if isinstance(value, bytes)]) == 2


def test_cancel_releases_worker_without_completed_or_draft_save(setup):
    data = ticket(setup).json()
    with connect(setup, data) as ws:
        ws.send_json({"type": "start", "ticket": data["ticket"]})
        ws.receive_json()
        ws.send_json({"type": "cancel"})
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    assert setup.workers[0].closed
    assert not setup.service._memory._leases


@pytest.mark.parametrize("phase", ["connect_stalled", "ready_stalled"])
def test_cancel_during_connection_or_model_start_releases_without_waiting_for_ready_timeout(setup, phase):
    setup.service.settings = replace(setup.service.settings, ready_timeout_seconds=5)
    started = threading.Event()
    setup.flags.update({phase: True, "started_event": started})
    data = ticket(setup).json()
    with connect(setup, data) as ws:
        ws.send_json({"type": "start", "ticket": data["ticket"]})
        assert started.wait(timeout=1)
        before = time.monotonic()
        ws.send_json({"type": "cancel"})
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
        assert time.monotonic() - before < 1
    assert setup.workers[0].closed
    assert not setup.service._memory._leases


def test_startup_timeout_is_not_reported_as_idle_recording(setup):
    setup.service.settings = replace(setup.service.settings, ready_timeout_seconds=.08)
    setup.flags["ready_stalled"] = True
    data = ticket(setup).json()
    with connect(setup, data) as ws:
        ws.send_json({"type": "start", "ticket": data["ticket"]})
        assert ws.receive_json()["code"] == "ASR_NOT_READY"
    assert setup.workers[0].closed
    assert not setup.service._memory._leases


@pytest.mark.parametrize(("worker_code", "public_code"), [
    ("WORKER_BUSY", "ASR_BUSY"), ("UPSTREAM_UNAVAILABLE", "ASR_UNAVAILABLE"),
    (["invalid-code-type"], "ASR_UNAVAILABLE")])
def test_worker_error_codes_are_normalized_without_internal_message(setup, worker_code, public_code):
    setup.flags["start_error"] = worker_code
    data = ticket(setup).json()
    with connect(setup, data) as ws:
        ws.send_json({"type": "start", "ticket": data["ticket"]})
        event = ws.receive_json()
        assert event["code"] == public_code
        assert "private" not in event["message"]
    assert not setup.service._memory._leases


def test_concurrent_buyer_cannot_take_second_model_slot(setup):
    first = ticket(setup, buyer="first").json()
    second = ticket(setup, buyer="second").json()
    with connect(setup, first) as a:
        a.send_json({"type": "start", "ticket": first["ticket"]})
        a.receive_json()
        with connect(setup, second) as b:
            b.send_json({"type": "start", "ticket": second["ticket"]})
            assert b.receive_json()["code"] == "ASR_BUSY"
        assert len(setup.workers) == 1
        a.send_json({"type": "cancel"})


def test_missing_final_is_not_reported_as_success(setup):
    setup.flags["premature"] = True
    data = ticket(setup).json()
    with connect(setup, data) as ws:
        ws.send_json({"type": "start", "ticket": data["ticket"]})
        ws.receive_json()
        ws.send_bytes(b"\x00\x00" * 1600)
        ws.receive_json()
        ws.send_json({"type": "finish"})
        assert ws.receive_json()["code"] == "ASR_UNAVAILABLE"


def test_final_timeout_preserves_partial_and_terminates_worker(setup):
    setup.flags["stalled"] = True
    data = ticket(setup).json()
    with connect(setup, data) as ws:
        ws.send_json({"type": "start", "ticket": data["ticket"]})
        ws.receive_json()
        ws.send_bytes(b"\x00\x00" * 1600)
        assert ws.receive_json()["type"] == "partial"
        ws.send_json({"type": "finish"})
        assert ws.receive_json()["code"] == "FINALIZE_TIMEOUT"
    assert setup.workers[0].closed
    assert not setup.service._memory._leases


def test_capabilities_reports_unavailable_and_local_quota_scope(setup):
    result = setup.client.get("/commerce/speech/capabilities?buyer_id=buyer-test").json()
    assert result["ready"] and result["quota_scope"] == "process-local-demo"
    setup.service.worker_ready.return_value = False
    result = setup.client.get("/commerce/speech/capabilities?buyer_id=buyer-test").json()
    assert result["enabled"] and not result["ready"] and result["code"] == "ASR_NOT_READY"


@pytest.mark.parametrize("endpoint", ["https://example.com", "http://10.0.0.1:18086", "http://169.254.169.254",
    "http://user:pass@127.0.0.1:18086", "http://127.0.0.1:18086?token=x", "file:///tmp/audio", "http://[::1]:123/other"])
def test_endpoint_rejects_public_metadata_credentials_and_redirect_paths(endpoint):
    with pytest.raises(ValueError):
        SpeechSettings(internal_endpoint=endpoint)


def test_internal_token_repr_does_not_expose_secret():
    value = SpeechSettings(internal_endpoint="https://10.0.0.1:18086", internal_token="only-for-test")
    assert "only-for-test" not in repr(value)
    assert value.stream_url == "wss://10.0.0.1:18086/stream"


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_timeouts_reject_non_finite_values(value):
    with pytest.raises(ValueError):
        SpeechSettings(final_timeout_seconds=value)


async def test_memory_tickets_expire_and_usage_is_not_refunded_twice():
    clock = [1000000.0]
    limits = MemorySpeechLimits(daily_seconds=5, clock=lambda: clock[0])
    item = new_ticket("buyer", ORIGIN, session_id=None, draft_id="draft")
    token = await limits.issue(item)
    clock[0] += 31
    with pytest.raises(SpeechError, match="授权"):
        await limits.consume(token)
    lease = await limits.acquire(item, 5, 140)
    await limits.release(lease, 64001)  # 进位为 3 秒，不能通过大量短片逃掉计量。
    await limits.release(lease, 0)
    remaining = await limits.acquire(new_ticket("buyer", ORIGIN, session_id=None, draft_id="draft"), 5, 140)
    assert remaining.seconds == 2
    await limits.release(remaining, 64000)
    with pytest.raises(SpeechError, match="上限"):
        await limits.acquire(item, 5, 140)
