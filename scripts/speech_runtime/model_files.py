"""固定公开模型版本及上游文件指纹；下载与启动均校验。"""
import hashlib
from pathlib import Path

MODEL = "funasr/paraformer-zh-streaming"
REVISION = "apache-2.0-20260804"
COMMIT = "fd2af606b37d7fb8b3b8a218c5be5b07b53ef6ba"
# 小文件先核对上游 Git blob 后固定 SHA-256，大文件直接核对上游 LFS SHA-256。
FILES = {
    "LICENSE": (11358, "sha256", "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"),
    "README.md": (3159, "sha256", "d24e63307ab08112836f3f8c2be89ec014898064f4aa3145a8d16b18b71fe40a"),
    "am.mvn": (11203, "sha256", "29b3c740a2c0cfc6b308126d31d7f265fa2be74f3bb095cd2f143ea970896ae5"),
    "config.yaml": (2940, "sha256", "35e6bf41f8c7eaf9a0f787af7fdc8fc5ed75fa8009ade7d3c2f3ef5bce20c648"),
    "configuration.json": (472, "sha256", "1aae0f45e3e503f52512eee4798d241611a44cc732a7a91d2e2d2f65dd9755be"),
    "example/asr_example.wav": (177572, "sha256", "a1bd32dc78493c123f9625a66deee562aed2895f53fbc39f2cca3be7e6f4f20f"),
    "model.pt": (880716041, "sha256", "4fdfb48ed4471777c9a511e96a2acae17f77cac9d709cc756634622769192a64"),
    "seg_dict": (8287834, "sha256", "59a2ef803a3f1648ad03a2e1480db1c1ee0c0d7dc4ef4dbd16cea33944329022"),
    "tokens.json": (93676, "sha256", "2b20c2b12572d682afff84ce1c8d560f67b8b32a4c1f21567411d141ed352127"),
}


def verify_file(path: Path, identity: tuple) -> None:
    size, algorithm, expected = identity
    if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
        raise ValueError("模型文件大小或路径不匹配：" + path.name)
    digest = hashlib.sha256() if algorithm == "sha256" else hashlib.sha1()
    if algorithm == "git-sha1":
        digest.update(f"blob {size}\0".encode())
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected:
        raise ValueError("模型文件指纹不匹配：" + path.name)


def verify_model(folder: Path, revision: str = REVISION) -> None:
    if revision not in (REVISION, COMMIT):
        raise ValueError("语音模型必须使用已固定的许可版本")
    for name, identity in FILES.items():
        verify_file(folder / name, identity)
