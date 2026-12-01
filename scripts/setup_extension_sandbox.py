"""准备可信镜像并固定摘要；不从上传包安装依赖，不修改全局 Docker 配置。"""
import argparse
import json
from pathlib import Path
import subprocess


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--image", default="python:3.11.14-slim-bookworm")
    parser.add_argument("--local-demo", action="store_true", help="仅允许本机回环地址的演示页面试运行")
    parser.add_argument("--runtime", choices=["runsc","kata-runtime"], default="", help="生产环境必须指定已安装的强隔离运行时")
    args = parser.parse_args()
    if not args.local_demo and not args.runtime:
        raise SystemExit("生产环境需 --runtime runsc 或 kata-runtime；本机演示需显式 --local-demo")
    if args.runtime:
        runtimes=json.loads(subprocess.check_output(["docker","info","--format","{{json .Runtimes}}"],text=True))
        if args.runtime not in runtimes:
            raise SystemExit("目标运行时未安装，请先部署隔离节点")
    context = subprocess.check_output(["docker", "context", "show"], text=True).strip()
    info = json.loads(subprocess.check_output(["docker", "context", "inspect", context], text=True))[0]
    host = info["Endpoints"]["docker"]["Host"]
    if not host.startswith("unix://"):
        raise SystemExit("首版仅支持本机 Unix socket；远程沙箱需独立部署")
    subprocess.run(["docker", "pull", args.image], check=True)
    image = json.loads(subprocess.check_output(["docker", "image", "inspect", args.image], text=True))[0]
    if image["Config"].get("Volumes"):
        raise SystemExit("不能使用带隐式数据卷的镜像")
    args.data_dir.mkdir(parents=True, exist_ok=True)
    path = args.data_dir / "extension-sandbox.json"
    path.write_text(json.dumps({"enabled": True, "image": image["Id"], "socket": host[7:], "local_demo": args.local_demo,"runtime":args.runtime}, indent=2))
    path.chmod(0o600)
    print("沙箱配置已保存：", path, "；镜像固定为", image["Id"])


if __name__ == "__main__":
    main()
