"""用本地 MeloTTS 合成采音回归集，输出可直接分发的单声道 FLAC。"""

import argparse
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import sherpa_onnx
import soundfile as sf
from scipy.signal import resample_poly

DATASET = Path(__file__).resolve().parents[3] / "eval/speech/v1"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--shard", type=int, default=0)
    parser.add_argument("--shards", type=int, default=1)
    args = parser.parse_args()
    if not 0 <= args.shard < args.shards:
        parser.error("分片参数无效")
    model = args.model_dir
    vits = sherpa_onnx.OfflineTtsVitsModelConfig(
        model=str(model / "model.onnx"),
        tokens=str(model / "tokens.txt"),
        lexicon=str(model / "lexicon.txt"),
        dict_dir=str(model / "dict"),
    )
    fst = ",".join(
        str(model / name)
        for name in ("phone.fst", "date.fst", "number.fst")
        if (model / name).is_file()
    )
    config = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(vits=vits, num_threads=2), rule_fsts=fst
    )
    tts = sherpa_onnx.OfflineTts(config)
    rows = [
        json.loads(line) for line in (DATASET / "cases.jsonl").read_text().splitlines()
    ]
    for row in rows[args.shard :: args.shards]:
        target = DATASET / row["audio"]
        target.parent.mkdir(exist_ok=True)
        options = sherpa_onnx.GenerationConfig()
        options.speed = row["speed"]
        utterance = tts.generate(row["reference"], options)
        rate = utterance.sample_rate
        divisor = math.gcd(rate, 16000)
        audio = resample_poly(utterance.samples, 16000 // divisor, rate // divisor)
        if (
            len(audio) < 4000
            or not np.isfinite(audio).all()
            or np.max(np.abs(audio)) < 0.01
        ):
            raise ValueError(f"{row['id']} 没有有效语音")
        snr = row["noise_snr_db"]
        if snr is not None:
            seed = int.from_bytes(
                hashlib.sha256(row["id"].encode()).digest()[:8], "big"
            )
            noise = np.random.default_rng(seed).normal(size=len(audio))
            audio += (
                noise
                * np.sqrt(np.mean(audio**2) / np.mean(noise**2))
                * 10 ** (-snr / 20)
            )
        audio /= max(1.0, np.max(np.abs(audio)) / 0.98)
        tmp = target.with_suffix(".part")
        sf.write(tmp, audio, 16000, format="FLAC", subtype="PCM_16")
        tmp.replace(target)


if __name__ == "__main__":
    main()
