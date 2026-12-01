"""用固定 Apache-2.0 公开样例验证真实 worker；不读取买家数据或麦克风。"""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import subprocess
import time
import wave

import httpx
import websockets

from .model_files import COMMIT, MODEL, REVISION, FILES, verify_file


async def verify(args):
    example = args.model_dir / "example/asr_example.wav"
    verify_file(example, FILES["example/asr_example.wav"])
    with wave.open(str(example)) as wav:
        assert wav.getframerate() == 16000 and wav.getnchannels() == 1 and wav.getsampwidth() == 2
        pcm = wav.readframes(wav.getnframes())
    async with httpx.AsyncClient(trust_env=False) as client:
        health = (await client.get(args.url + "/health")).json()
    events, first_text_at = [], None
    started = time.perf_counter()
    async with websockets.connect(args.url.replace("http", "ws", 1) + "/stream", proxy=None) as socket:
        await socket.send(json.dumps({"type": "start", "recording_id": "public-sample-verification", "sample_rate": 16000, "format": "pcm_s16le", "max_duration_seconds": 120}))
        ready = json.loads(await socket.recv())
        if ready["type"] != "ready":
            raise RuntimeError("真实 worker 未就绪")
        audio_started = time.perf_counter()
        finished_at = None

        async def send():
            nonlocal finished_at
            for offset in range(0, len(pcm), 3200):
                await socket.send(pcm[offset:offset + 3200])
                await asyncio.sleep(.1)
            finished_at = time.perf_counter()
            await socket.send(json.dumps({"type": "finish"}))

        sender = asyncio.create_task(send())
        async for raw in socket:
            event = json.loads(raw)
            event["elapsed_seconds"] = round(time.perf_counter() - audio_started, 4)
            events.append(event)
            if event["type"] in ("partial", "final") and event.get("text") and first_text_at is None:
                first_text_at = time.perf_counter()
            if event["type"] in ("error", "completed"):
                break
        await sender
    ended = time.perf_counter()
    completed = next((event for event in events if event["type"] == "completed"), None)
    final = next((event for event in reversed(events) if event["type"] == "final"), None)
    result = {
        "status": "passed" if completed and final and final.get("text") else "failed",
        "source": f"https://huggingface.co/{MODEL}/blob/{COMMIT}/example/asr_example.wav",
        "license": "Apache-2.0", "revision": REVISION, "sample_sha256": hashlib.sha256(example.read_bytes()).hexdigest(),
        "health": health, "audio_seconds": len(pcm) / 32000, "total_wall_seconds": ended - started,
        "first_text_seconds": None if first_text_at is None else first_text_at - audio_started,
        "finish_to_completed_seconds": None if finished_at is None else ended - finished_at,
        "inference_seconds": completed.get("inference_seconds") if completed else None,
        "inference_rtf": completed.get("inference_seconds", 0) / (len(pcm) / 32000) if completed else None,
        "events": events,
        "scope": "单条公开样例连通性与耗时诊断，不代表中文准确率或p95验收",
    }
    if args.pid:
        children = subprocess.check_output(["pgrep", "-P", str(args.pid)], text=True).split()
        result["process_rss_kib"] = subprocess.check_output(["ps", "-o", "pid=,ppid=,rss=,comm=", "-p", ",".join([str(args.pid), *children])], text=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({key: value for key, value in result.items() if key not in ("events", "process_rss_kib")}, ensure_ascii=False, indent=2))
    if result["status"] != "passed":
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, default=Path.home() / ".cache/globex/asr/paraformer-zh-streaming")
    parser.add_argument("--url", default="http://127.0.0.1:18086")
    parser.add_argument("--pid", type=int)
    parser.add_argument("--output", type=Path, required=True)
    asyncio.run(verify(parser.parse_args()))
