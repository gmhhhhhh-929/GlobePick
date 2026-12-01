"""下载固定版本到本机缓存，逐文件校验；不安装依赖、不修改业务配置。"""
import argparse
import os
from pathlib import Path
import urllib.request

try:
    from speech_runtime.model_files import COMMIT, FILES, MODEL, REVISION, verify_file, verify_model
except ModuleNotFoundError:
    from scripts.speech_runtime.model_files import COMMIT, FILES, MODEL, REVISION, verify_file, verify_model


def download(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, identity in FILES.items():
        target = folder / name
        if target.exists():
            verify_file(target, identity)
            print(f"已校验 {name}", flush=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(target.name + ".part")
        try:
            request = urllib.request.Request(f"https://huggingface.co/{MODEL}/resolve/{COMMIT}/{name}", headers={"User-Agent": "globex-speech-setup/1"})
            with urllib.request.urlopen(request, timeout=60) as response, temp.open("wb") as output:
                total = 0
                while chunk := response.read(1024 * 1024):
                    total += len(chunk)
                    if total > identity[0]:
                        raise ValueError("下载超过固定文件大小")
                    output.write(chunk)
            verify_file(temp, identity)
            os.replace(temp, target)
            print(f"已下载并校验 {name} ({identity[0]} bytes)", flush=True)
        finally:
            temp.unlink(missing_ok=True)
    verify_model(folder)
    print(f"模型就绪：{MODEL}@{REVISION} → {folder}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, default=Path.home() / ".cache/globex/asr/paraformer-zh-streaming")
    download(parser.parse_args().model_dir.expanduser().resolve())
