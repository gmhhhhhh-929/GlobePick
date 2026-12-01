"""启动入口不应静默回到独立交易库，也不能停掉商家共用的服务。"""
from pathlib import Path

import pytest

from scripts.dev import launcher_command


@pytest.fixture
def project(tmp_path: Path) -> Path:
    globex = tmp_path / "课程/线上版本/项目工程/globex-agent"
    globex.mkdir(parents=True)
    commerce = tmp_path / "公共工程/commerce-service"
    (commerce / "scripts").mkdir(parents=True)
    (commerce / "scripts/start_local.py").touch()
    (commerce / ".venv/bin").mkdir(parents=True)
    (commerce / ".venv/bin/python").touch()
    knowledge = tmp_path / "公共工程/knowledge-service"
    knowledge.mkdir()
    (knowledge / "pyproject.toml").touch()
    return globex


def test_start_and_check_include_dependencies_but_stop_only_globex(project):
    for action in ("start", "check"):
        command = launcher_command(action, project=project)
        assert command[-3:] == ["--services", "globex", "--with-dependencies"]
    command = launcher_command("stop", project=project)
    assert command[-3:] == ["stop", "--services", "globex"]


def test_partial_checkout_has_actionable_error(project):
    (project.parents[3] / "公共工程/knowledge-service/pyproject.toml").unlink()
    with pytest.raises(RuntimeError, match="保持原目录结构"):
        launcher_command("start", project=project)


def test_missing_environment_has_install_command(project):
    (project.parents[3] / "公共工程/commerce-service/.venv/bin/python").unlink()
    with pytest.raises(RuntimeError, match="uv sync --python 3.13 --extra server"):
        launcher_command("check", project=project)


def test_prompt_override_is_explicit_and_start_only(project):
    assert launcher_command("start", project=project, prompt_pin="p-test")[-2:] == ["--globex-prompt-pin", "p-test"]
    with pytest.raises(ValueError, match="只能用于 start"):
        launcher_command("stop", project=project, prompt_pin="p-test")
