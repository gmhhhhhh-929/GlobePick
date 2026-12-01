"""扫描可提交文件或暂存区，报告只包含位置和规则，不输出凭据原文。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(root), *args], stderr=subprocess.PIPE)


def private_path(name: str) -> bool:
    path = Path(name)
    return (
        (path.name == ".env" or path.name.startswith(".env."))
        and path.name != ".env.example"
    ) or path.name.endswith(".local.env") or bool(
        {".secrets", "secrets"} & set(path.parts)
    ) or path.suffix.lower() in {".pem", ".key", ".p12", ".pfx", ".jks", ".keystore"} or (
        path.name in {".netrc", ".pypirc", "credentials.json"}
        or (path.name.startswith("service-account") and path.suffix == ".json")
    )


def scan(root: Path, *, staged: bool = False, executable: str = "gitleaks") -> dict:
    """暂存检查读取整个索引快照，防止工作区已改、暂存区仍有凭据。"""
    if not shutil.which(executable):
        raise RuntimeError("缺少 gitleaks，请先安装；凭据检查不会静默跳过")
    args = ["ls-files", "--cached", "-z"]
    if not staged:
        args += ["--others", "--exclude-standard"]
    names = sorted({n for n in git(root, *args, "--", ".").decode().split("\0") if n})
    prefix = git(root, "rev-parse", "--show-prefix").decode().strip()
    findings = []
    scanned = 0
    with tempfile.TemporaryDirectory(prefix="globex-secret-check-") as folder:
        temp = Path(folder)
        source = temp / "source"
        source.mkdir()
        for name in names:
            path = root / name
            if not staged and not path.exists() and not path.is_symlink():
                continue
            if private_path(name):
                findings.append({"file": name, "line": 1, "rule": "private-file"})
                continue
            if path.is_symlink():
                findings.append({"file": name, "line": 1, "rule": "symlink-not-scanned"})
                continue
            dest = source / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            if staged:
                entry = git(root, "ls-files", "--stage", "--", name).decode()
                if not entry.startswith("100"):
                    findings.append({"file": name, "line": 1, "rule": "non-regular-index-entry"})
                    continue
                dest.write_bytes(git(root, "show", ":" + prefix + name))
            elif path.is_file():
                shutil.copyfile(path, dest)
            else:
                continue
            scanned += 1
        # 配置取工具自身版本；禁止环境变量将检查替换成其他规则。
        env = {k: v for k, v in os.environ.items() if not k.startswith("GITLEAKS_")}
        config = root / ".gitleaks.toml"
        if staged:
            config = temp / ".gitleaks.toml"
            config.write_bytes(git(root, "show", ":" + prefix + ".gitleaks.toml"))
        report = temp / "report.json"
        result = subprocess.run([
            executable, "dir", str(source), "--config", str(config),
            "--redact=100", "--no-banner", "--no-color", "--ignore-gitleaks-allow",
            "--gitleaks-ignore-path", str(temp / "no-ignore-file"),
            "--max-archive-depth", "2", "--report-format", "json", "--report-path", str(report),
        ], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode not in (0, 1) or not report.is_file():
            raise RuntimeError("凭据扫描未完成；请检查 gitleaks 安装及规则配置（未输出原始日志）")
        rows = json.loads(report.read_text())
        if result.returncode == 1 and not rows:
            raise RuntimeError("扫描器异常退出但未生成命中记录，不能视为通过")
        for row in rows:
            filename = row["File"]
            if filename.startswith(str(source) + os.sep):
                filename = filename[len(str(source)) + 1:]
            findings.append({"file": filename, "line": row["StartLine"], "rule": row["RuleID"]})
    return {"mode": "staged" if staged else "worktree", "scanned_files": scanned,
            "passed": not findings, "findings": findings}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staged", action="store_true")
    parser.add_argument("--report", type=Path, help="只保存已脱敏的位置报告")
    args = parser.parse_args()
    try:
        report = scan(PROJECT_ROOT, staged=args.staged)
    except (RuntimeError, OSError, subprocess.SubprocessError):
        print("凭据检查未完成，请确认 Git、gitleaks 和扫描规则可用；禁止跳过检查后发布。")
        return 2
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    for item in report["findings"][:40]:
        print(f'{item["file"]}:{item["line"]} [{item["rule"]}]')
    print(f'扫描 {report["scanned_files"]} 个文件，发现 {len(report["findings"])} 项，'
          + ("通过" if report["passed"] else "未通过"))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
