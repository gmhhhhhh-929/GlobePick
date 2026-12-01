"""准备固定 Pillow 解码镜像；只有管理员运行，不接受买家上传的依赖或程序。"""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--data-dir",type=Path,required=True)
    parser.add_argument("--local-demo",action="store_true")
    parser.add_argument("--runtime",choices=["runsc","kata-runtime"],default="")
    args=parser.parse_args()
    if not args.local_demo and not args.runtime:
        parser.error("生产需指定 runsc/kata-runtime；本机验证需显式 --local-demo")
    context=subprocess.check_output(["docker","context","show"],text=True).strip()
    host=json.loads(subprocess.check_output(["docker","context","inspect",context],text=True))[0]["Endpoints"]["docker"]["Host"]
    if not host.startswith("unix://"):
        raise SystemExit("仅支持本机 Unix socket")
    base="python:3.11.14-slim-bookworm"
    subprocess.run(["docker","pull",base],check=True)
    info=json.loads(subprocess.check_output(["docker","image","inspect",base],text=True))[0]
    immutable=info["RepoDigests"][0]
    with tempfile.TemporaryDirectory(prefix="globex-image-build-") as folder:
        Path(folder,"Dockerfile").write_text(f"FROM {immutable}\nRUN pip install --no-cache-dir Pillow==12.3.0\n")
        subprocess.run(["docker","build","-t","globex-image-decoder:v1",folder],check=True)
    image=json.loads(subprocess.check_output(["docker","image","inspect","globex-image-decoder:v1"],text=True))[0]
    target=args.data_dir / "image-decoder" / "extension-sandbox.json"
    target.parent.mkdir(parents=True,exist_ok=True)
    target.write_text(json.dumps({"image":image["Id"],"socket":host[7:],"enabled":True,"local_demo":args.local_demo,"runtime":args.runtime}))
    target.chmod(0o600)
    print("图片解码环境已配置：",target)


if __name__=="__main__":
    main()
