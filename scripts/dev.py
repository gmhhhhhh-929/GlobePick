"""Globex 开发入口：默认使用仓库内依赖，--workspace 保留课程工作区。"""
from pathlib import Path
import sys

# 同时支持 python scripts/dev.py 和 python -m scripts.dev。
PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

from scripts.workspace_dev import launcher_command  # 保留原入口的程序调用兼容


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if "--workspace" in args:
        args.remove("--workspace")
        from scripts.workspace_dev import main as workspace_main
        return workspace_main(args)
    from scripts.local_dev import main as local_main
    return local_main(args)


if __name__ == "__main__":
    raise SystemExit(main())
