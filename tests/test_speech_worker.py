"""语音 worker 协议与进程取消契约，不加载权重、不依赖麦克风。"""
import asyncio
import json
from pathlib import Path
import sys

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from scripts.speech_server import CHUNK_BYTES, Config, ModelProcess, create_app

TOKEN = "test-internal-token-not-a-real-credential"
HEADERS = {"Authorization": "Bearer " + TOKEN}


class FakeModel:
    def __init__(self):
        self.ready = False
        self.calls = []
        self.text = ""
        self.resets = 0

    async def start(self):
        self.ready = True

    async def close(self):
        self.ready = False

    async def reset(self):
        self.text = ""
        self.resets += 1

    async def infer(self, pcm, final):
        self.calls.append((len(pcm), final))
        await asyncio.sleep(.01)
        self.text += "末句" if final else "选购"
        return {"text": self.text, "inference_seconds": .01}


def start(recording_id="recording-1", **kwargs):
    return {"type": "start", "recording_id": recording_id, "sample_rate": 16000, "format": "pcm_s16le", "max_duration_seconds": 120, **kwargs}


@pytest.fixture
def client():
    model = FakeModel()
    with TestClient(create_app(Config(Path("/unused"), token=TOKEN), model)) as client:
        yield client, model


def test_auth_and_origin_prevent_direct_browser_access(client):
    client, _ = client
    assert client.get("/health").status_code == 401
    assert client.get("/health", headers=HEADERS).json()["ready"] is True
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/stream", headers={**HEADERS, "Origin": "https://evil.example"}):
            pass
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/stream"):
            pass


def test_chunks_tail_and_final_order(client):
    client, model = client
    with client.websocket_connect("/stream", headers=HEADERS) as ws:
        ws.send_json(start())
        assert ws.receive_json()["type"] == "ready"
        for _ in range(6):
            ws.send_bytes(b"\0" * 3200)
        partial = ws.receive_json()
        assert partial["type"] == "partial"
        assert partial["text"] == "选购"
        ws.send_bytes(b"\0" * 3200)
        ws.send_json({"type": "finish"})
        final, completed = ws.receive_json(), ws.receive_json()
        assert final["type"] == "final" and final["text"] == "选购末句"
        assert final["revision"] > partial["revision"]
        assert completed["type"] == "completed" and completed["audio_seconds"] == .7
        assert model.calls == [(CHUNK_BYTES, False), (3200, True)]


def test_empty_finish_still_final_and_no_cache_reuse(client):
    client, model = client
    for number in range(2):
        with client.websocket_connect("/stream", headers=HEADERS) as ws:
            ws.send_json(start(f"recording-{number}"))
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({"type": "finish"})
            assert ws.receive_json()["text"] == ""
            assert ws.receive_json()["type"] == "completed"
    assert model.resets >= 4
    assert model.calls == []


def test_busy_rejects_second_recording_and_cancel_never_completes(client):
    client, _ = client
    with client.websocket_connect("/stream", headers=HEADERS) as first:
        first.send_json(start())
        assert first.receive_json()["type"] == "ready"
        with client.websocket_connect("/stream", headers=HEADERS) as second:
            second.send_json(start("recording-2"))
            assert second.receive_json()["code"] == "WORKER_BUSY"
        first.send_json({"type": "cancel"})
        with pytest.raises(WebSocketDisconnect):
            first.receive_json()


@pytest.mark.parametrize("value", [start(format="webm"), start(sample_rate=48000), start(max_duration_seconds=121), start(max_duration_seconds=True), start(recording_id="../other")])
def test_invalid_start(value, client):
    client, _ = client
    with client.websocket_connect("/stream", headers=HEADERS) as ws:
        ws.send_json(value)
        assert ws.receive_json()["code"] == "AUDIO_INVALID"


@pytest.mark.parametrize("frame", [b"\0", b"", b"\0" * 32770])
def test_invalid_audio_frames(frame, client):
    client, _ = client
    with client.websocket_connect("/stream", headers=HEADERS) as ws:
        ws.send_json(start())
        assert ws.receive_json()["type"] == "ready"
        ws.send_bytes(frame)
        assert ws.receive_json()["code"] == "AUDIO_INVALID"


def test_duration_limit_is_server_validated(client):
    client, _ = client
    with client.websocket_connect("/stream", headers=HEADERS) as ws:
        ws.send_json(start(max_duration_seconds=1))
        assert ws.receive_json()["type"] == "ready"
        ws.send_bytes(b"\0" * 32002)
        assert ws.receive_json()["code"] == "AUDIO_INVALID"


def test_cancel_during_final_inference_releases_session(client):
    client, model = client
    async def slow_infer(pcm, final):
        await asyncio.sleep(60)
        raise AssertionError("取消后不应该完成推理")
    model.infer = slow_infer
    with client.websocket_connect("/stream", headers=HEADERS) as ws:
        ws.send_json(start())
        assert ws.receive_json()["type"] == "ready"
        ws.send_bytes(b"\0" * 3200)
        ws.send_json({"type": "finish"})
        ws.send_json({"type": "cancel"})
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    assert client.get("/health", headers=HEADERS).json()["busy"] is False


def test_idle_timeout_closes_recording():
    with TestClient(create_app(Config(Path("/unused"), token=TOKEN, idle_seconds=.03), FakeModel())) as client:
        with client.websocket_connect("/stream", headers=HEADERS) as ws:
            ws.send_json(start())
            assert ws.receive_json()["type"] == "ready"
            assert ws.receive_json()["code"] == "FINALIZE_TIMEOUT"


@pytest.mark.asyncio
async def test_process_cancel_kills_inference_before_reload():
    program = "import sys,json,time;print(json.dumps({'type':'loaded'}),flush=True)\nfor line in sys.stdin:\n time.sleep(60)\n"
    config = Config(Path("/unused"), infer_timeout=2, load_timeout=5)
    model = ModelProcess(config, [sys.executable, "-u", "-c", program])
    await model.start()
    previous = model.process
    pending = asyncio.create_task(model.infer(b"\0" * 3200, False))
    await asyncio.sleep(.05)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert previous.returncode is not None
    await model.recovery
    assert model.ready and model.process.pid != previous.pid
    await model.close()


@pytest.mark.asyncio
async def test_process_timeout_is_not_success():
    program = "import json,time;print(json.dumps({'type':'loaded'}),flush=True);time.sleep(60)"
    model = ModelProcess(Config(Path("/unused"), infer_timeout=.05, load_timeout=5), [sys.executable, "-u", "-c", program])
    await model.start()
    previous = model.process
    with pytest.raises(TimeoutError):
        await model.reset()
    assert previous.returncode is not None
    await model.close()


@pytest.mark.asyncio
async def test_model_process_does_not_inherit_business_credentials(monkeypatch):
    for key in ("LLM_API_KEY", "DATABASE_URL", "ASR_INTERNAL_TOKEN", "HTTPS_PROXY", "PYTHONPATH"):
        monkeypatch.setenv(key, "test-only-value")
    program = "import sys,json,os;print(json.dumps({'type':'loaded'}),flush=True)\nfor line in sys.stdin:\n print(json.dumps({'type':'result','leaked':any(k in os.environ for k in ['LLM_API_KEY','DATABASE_URL','ASR_INTERNAL_TOKEN','HTTPS_PROXY','PYTHONPATH']),'offline':os.getenv('HF_HUB_OFFLINE'),'threads':os.getenv('OMP_NUM_THREADS')}),flush=True)\n"
    model = ModelProcess(Config(Path("/unused")), [sys.executable, "-u", "-c", program])
    await model.start()
    result = await model.reset()
    assert result["leaked"] is False
    assert result["offline"] == "1" and result["threads"] == "1"
    await model.close()
