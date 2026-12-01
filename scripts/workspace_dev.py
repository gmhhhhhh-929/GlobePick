"""从 Globex 目录启动本机共享服务栈，保留原配置和业务数据。"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys


GLOBEX = Path(__file__).resolve().parents[1]


def launcher_command(action: str, *, project: Path = GLOBEX, prompt_pin: str | None = None) -> list[str]:
    # uv 的相对路径依赖以课程仓库为布局；不猜测其它目录中的公共库。
    repo = project.parents[3]
    commerce = repo / "公共工程/commerce-service"
    knowledge = repo / "公共工程/knowledge-service"
    launcher = commerce / "scripts/start_local.py"
    if not launcher.is_file() or not (knowledge / "pyproject.toml").is_file():
        raise RuntimeError(
            "缺少相邻的公共工程。请同时检出课程仓库中的 globex-agent、"
            "公共工程/commerce-service 和 公共工程/knowledge-service，保持原目录结构；"
            "只复制 Globex 目录不能安装当前的本地路径依赖。"
        )
    python = commerce / ".venv/bin/python"
    if not python.is_file():
        raise RuntimeError(
            "公共交易服务尚未安装依赖。请先在 ../../../../公共工程/commerce-service 执行 "
            "uv sync --python 3.13 --extra server --group dev，再按 README 安装知识服务和 Globex 依赖。"
        )
    command = [str(python), str(launcher), action, "--services", "globex"]
    if action in {"start", "check"}:
        command.append("--with-dependencies")
    if prompt_pin:
        if action != "start":
            raise ValueError("--globex-prompt-pin 只能用于 start")
        command.extend(["--globex-prompt-pin", prompt_pin])
    return command


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "start", "status", "stop"))
    parser.add_argument("--globex-prompt-pin", help="仅本次启动显式选择已登记的 Prompt 版本")
    args = parser.parse_args(argv)
    try:
        command = launcher_command(args.action, prompt_pin=args.globex_prompt_pin)
        # editable .pth 含中文目录，必须在解释器启动前指定 UTF-8。
        env = dict(os.environ, PYTHONUTF8="1")
        env["LC_ALL"] = "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8"
        result = subprocess.run(command, cwd=GLOBEX, env=env)
        if result.returncode == 0 and args.action == "start":
            print("Globex 后端已就绪：http://127.0.0.1:8000")
            print("前端另开终端运行：npm --prefix frontend run dev -- --host 127.0.0.1 --port 5173 --strictPort")
        elif result.returncode == 0 and args.action == "stop":
            print("已停止 Globex 后端；共享服务保留，供其它 Agent 继续使用。")
        return result.returncode
    except (RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
