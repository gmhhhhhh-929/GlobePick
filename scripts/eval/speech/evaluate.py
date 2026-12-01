"""按切分评分或核验语音集，支持从固定本机 ASR 取得预测。"""

import argparse
import asyncio
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import unicodedata

DATASET = Path(__file__).resolve().parents[3] / "eval/speech/v1"


def load_rows():
    return [
        json.loads(line) for line in (DATASET / "cases.jsonl").read_text().splitlines()
    ]


def validate(rows):
    import numpy as np
    import soundfile as sf

    checksums = dict(
        line.split("  ", 1)[::-1]
        for line in (DATASET / "audio.sha256").read_text().splitlines()
    )
    if set(checksums) != {r["audio"] for r in rows}:
        raise ValueError("语音文件指纹与清单不一致")
    counts, families, fingerprints = Counter(), defaultdict(set), set()
    duration = 0.0
    files = set()
    for row in rows:
        file = DATASET / row["audio"]
        if hashlib.sha256(file.read_bytes()).hexdigest() != checksums[row["audio"]]:
            raise ValueError(f"{row['id']} 文件指纹发生变化")
        audio, rate = sf.read(file, dtype="int16")
        if (
            rate != 16000
            or audio.ndim != 1
            or not 1600 < len(audio) <= 120 * rate
            or not np.any(audio)
        ):
            raise ValueError(f"{row['id']} 的音频格式或有效时长异常")
        digest = hashlib.sha256(audio.astype("<i2").tobytes()).hexdigest()
        if digest in fingerprints:
            raise ValueError(f"{row['id']} 的音频与其他样本相同")
        fingerprints.add(digest)
        duration += len(audio) / rate
        files.add(file.resolve())
        counts[row["category"], row["split"]] += 1
        families[row["family"]].add(row["split"])
    groups = {"shopping", "brand_mix", "numbers", "corrections", "acoustics"}
    if set(counts) != {(g, s) for g in groups for s in ("dev", "holdout")}:
        raise ValueError("语音小类或切分不完整")
    if any(counts[g, "dev"] != 20 or counts[g, "holdout"] != 80 for g in groups):
        raise ValueError("每组必须有 20 条开发和 80 条留出音频")
    if any(len(splits) != 1 for splits in families.values()):
        raise ValueError("同一句型家族跨切分")
    if (
        len(set(r["id"] for r in rows)) != len(rows)
        or len({r["reference"] for r in rows}) != len(rows)
        or files != {p.resolve() for p in (DATASET / "audio").glob("*.flac")}
    ):
        raise ValueError("语音清单重复或与文件不一致")
    return {
        "unique_audio": len(fingerprints),
        "total_seconds": round(duration, 3),
        "families": len(families),
        "by_category": dict(sorted(Counter(r["category"] for r in rows).items())),
    }


def normalize(text):
    return "".join(
        c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum()
    )


def distance(a, b):
    costs = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        last, costs = costs, [i]
        for j, cb in enumerate(b, 1):
            costs.append(min(costs[-1] + 1, last[j] + 1, last[j - 1] + (ca != cb)))
    return costs[-1]


def score(cases, predictions):
    mapping = {r["id"]: r["text"] for r in predictions}
    if len(mapping) != len(predictions) or set(mapping) != {r["id"] for r in cases}:
        raise ValueError("预测 ID 必须不重不漏，并与当前选取的用例完全一致")
    groups = defaultdict(Counter)
    for row in cases:
        hyp = normalize(mapping[row["id"]])
        ref = normalize(row["reference"])
        group = groups[row["category"]]
        group["cases"] += 1
        group["reference_chars"] += len(ref)
        group["edit_distance"] += distance(ref, hyp)
        group["exact"] += ref == hyp
    return {
        name: {**metrics, "cer": metrics["edit_distance"] / metrics["reference_chars"]}
        for name, metrics in groups.items()
    }


async def transcribe(cases):
    import soundfile as sf
    from websockets.asyncio.client import connect

    predictions = []
    token = os.environ.get("ASR_INTERNAL_TOKEN")
    auth = {"Authorization": f"Bearer {token}"} if token else {}
    for row in cases:
        pcm, rate = sf.read(DATASET / row["audio"], dtype="int16")
        raw = pcm.astype("<i2").tobytes()
        async with (
            asyncio.timeout(180),
            connect(
                "ws://127.0.0.1:18086/stream",
                proxy=None,
                open_timeout=10,
                additional_headers=auth,
            ) as ws,
        ):
            await ws.send(
                json.dumps(
                    {
                        "type": "start",
                        "recording_id": row["id"],
                        "sample_rate": rate,
                        "format": "pcm_s16le",
                        "max_duration_seconds": 120,
                    }
                )
            )
            if json.loads(await ws.recv())["type"] != "ready":
                raise RuntimeError("本机单路 ASR 尚未就绪")

            async def produce():
                for index in range(0, len(raw), 3200):
                    await ws.send(raw[index : index + 3200])
                    await asyncio.sleep(0.10)
                await ws.send('{"type":"finish"}')

            sender = asyncio.create_task(produce())
            finals = {}
            try:
                async for message in ws:
                    event = json.loads(message)
                    if event["type"] == "error":
                        raise RuntimeError(event.get("code", "ASR_ERROR"))
                    if event["type"] == "final":
                        finals[event["segment_id"]] = event["text"]
                    if event["type"] == "completed":
                        predictions.append(
                            {"id": row["id"], "text": "".join(finals.values())}
                        )
                        break
            finally:
                sender.cancel()
                await asyncio.gather(sender, return_exceptions=True)
    return predictions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=["dev", "holdout"], default="dev")
    parser.add_argument(
        "--one-per-category", action="store_true", help="每类只选一条，仅作冒烟"
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--predictions", type=Path)
    modes.add_argument("--local-worker", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    rows = load_rows()
    report = validate(rows)
    if args.predictions or args.local_worker:
        rows = [r for r in rows if r["split"] == args.split]
        if args.one_per_category:
            rows = [
                next(r for r in rows if r["category"] == g)
                for g in sorted({r["category"] for r in rows})
            ]
        predictions = (
            asyncio.run(transcribe(rows))
            if args.local_worker
            else [
                json.loads(line) for line in args.predictions.read_text().splitlines()
            ]
        )
        report.update(
            split=args.split,
            scope="smoke" if args.one_per_category else "complete_split",
            scores=score(rows, predictions),
            predictions=predictions,
        )
    output = json.dumps(report, indent=2, ensure_ascii=False)
    print(output)
    if args.output:
        args.output.write_text(output + "\n")


if __name__ == "__main__":
    main()
