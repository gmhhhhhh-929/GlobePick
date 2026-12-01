"""凭据配置和真实扫描器的边界测试；所有口令在测试中临时生成。"""
from dataclasses import replace
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import io
import tarfile

import pytest

from app.infrastructure.settings import Settings, _load_environment, load_settings
from scripts.check_secrets import PROJECT_ROOT, private_path, scan


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    shutil.copy(PROJECT_ROOT / ".gitleaks.toml", root)
    return root


def test_sensitive_settings_use_env_and_never_appear_in_repr(monkeypatch, tmp_path):
    secret = secrets.token_urlsafe(24)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    names = {"LLM_API_KEY": "llm_api_key", "EMBEDDING_API_KEY": "embedding_api_key",
             "RERANKER_API_KEY": "reranker_api_key", "TAVILY_API_KEY": "tavily_api_key",
             "LANGFUSE_SECRET_KEY": "langfuse_secret_key", "MODEL_MASTER_KEY": "model_master_key",
             "IDENTITY_HMAC_SECRET": "identity_hmac_secret"}
    for name in names:
        monkeypatch.setenv(name, secret)
    database = f"mysql+aiomysql://user:{secret}@localhost/db"
    redis = f"redis://user:{secret}@localhost:6379/0"
    monkeypatch.setenv("DATABASE_URL", database)
    monkeypatch.setenv("REDIS_URL", redis)
    value = load_settings()
    assert all(getattr(value, field) == secret for field in names.values())
    assert value.database_url == database and value.redis_url == redis
    assert secret not in repr(value)
    urls = {field: f"https://user:{secret}@example.invalid" for field in (
        "llm_base_url", "embedding_base_url", "qdrant_url", "reranker_base_url",
        "otlp_endpoint", "otlp_traces_endpoint", "multimodal_base_url")}
    assert secret not in repr(replace(value, **urls))
    assert Settings.__dataclass_fields__["database_url"].repr is False


def test_environment_overrides_local_credentials_and_legacy_mysql(monkeypatch, tmp_path):
    secret = secrets.token_urlsafe(24)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_API_KEY", secret)
    local = tmp_path / ".env"
    local.write_text("LLM_API_KEY=local-placeholder\n")
    _load_environment(local)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    legacy = f"mysql+aiomysql://user:{secret}@localhost/db"
    monkeypatch.setenv("MYSQL_URL", legacy)
    assert load_settings().llm_api_key == secret
    assert load_settings().database_url == legacy
    monkeypatch.delenv("MYSQL_URL")
    assert load_settings().database_url.startswith("sqlite+aiosqlite:///")


@pytest.mark.parametrize("name", [".env", ".env.production", "frontend/.env.local",
    "config/service.local.env", "certs/private.pem", "x/.secrets/key", "config/secrets/file",
    "x/service-account-app.json", "x/.netrc", "x/client.p12"])
def test_private_file_policy(name):
    assert private_path(name)


def test_example_credentials_are_empty():
    from dotenv import dotenv_values
    values = dotenv_values(PROJECT_ROOT / ".env.example")
    assert values["LLM_API_KEY"] == ""
    assert values["DATABASE_URL"] == "" and values["REDIS_URL"] == ""
    assert not private_path(".env.example")
    assert not private_path("configs/retrieval.shared.env")


@pytest.mark.parametrize("filename,template,rule", [
    ("application.yaml", "password: {secret}\n", "globex-config-password"),
    ("application-test.yml", "  password: '{secret}'\n", "globex-config-password"),
    ("service.env", "MYSQL_PASSWORD={secret}\n", "globex-config-password"),
    ("config.json", '{{"password": "{secret}"}}\n', "globex-config-password"),
    ("example.txt", "mysql+aiomysql://user:{secret}@localhost/db", "globex-url-password"),
    ("config.yaml", 'password: ${{DB_PASSWORD:{secret}}}', "globex-secret-default"),
])
def test_plaintext_and_env_default_are_blocked_without_disclosure(repo, filename, template, rule):
    # 故意用低熵数字，确保检查不只依赖随机 API Key 的熵。
    secret = str(10 ** 7 + secrets.randbelow(100))
    (repo / filename).write_text(template.format(secret=secret))
    report = scan(repo)
    assert not report["passed"]
    assert any(row["rule"] == rule for row in report["findings"])
    assert secret not in json.dumps(report)


def test_environment_references_and_source_checksums_are_allowed(repo):
    (repo / "application.yaml").write_text('password: ${DB_PASSWORD}\napi_key: "${MODEL_API_KEY}"\nLLM_API_KEY: ${LLM_API_KEY:?required}\n')
    (repo / "report.json").write_text(json.dumps({"tests/test_queue_api.py": "a" * 64}))
    assert scan(repo)["passed"]


@pytest.mark.parametrize("filename,login,host", [
    ("test_central_commerce.py", "secret:password", "commerce.test"),
    ("test_speech_routes.py", "user:pass", "127.0.0.1:18086"),
])
def test_rejected_url_fixture_exception_requires_exact_file_and_value(repo, filename, login, host):
    fixture = repo / "tests" / filename
    fixture.parent.mkdir(exist_ok=True)
    url = f"http://{login}@{host}"
    fixture.write_text(url)
    assert scan(repo)["passed"]

    # 相同虚构地址出现在业务代码中仍应拦截，不能豁免整个地址或测试目录。
    production = repo / "app.py"
    production.write_text(url)
    assert any(row["file"] == "app.py" and row["rule"] == "globex-url-password"
               for row in scan(repo)["findings"])
    production.unlink()

    fixture.write_text(f"http://user:{secrets.token_urlsafe(24)}@{host}")
    assert any(row["rule"] == "globex-url-password" for row in scan(repo)["findings"])


def test_staged_blob_is_scanned_even_if_worktree_was_cleaned(repo):
    secret = secrets.token_urlsafe(24)
    config = repo / "application.yaml"
    config.write_text(f"password: {secret}\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    config.write_text("password: ${DB_PASSWORD}\n")
    assert scan(repo)["passed"]
    assert not scan(repo, staged=True)["passed"]


def test_ignored_local_env_is_not_read_but_forced_tracking_is_blocked(repo):
    (repo / ".gitignore").write_text(".env*\n!.env.example\n")
    (repo / ".env.production").write_text("LLM_API_KEY=" + secrets.token_urlsafe(24))
    (repo / ".env.example").write_text("LLM_API_KEY=\n")
    assert scan(repo)["passed"]
    subprocess.run(["git", "-C", str(repo), "add", "-f", ".env.production"], check=True)
    assert any(r["rule"] == "private-file" for r in scan(repo)["findings"])


def test_scanner_missing_fails_closed(repo):
    with pytest.raises(RuntimeError, match="缺少 gitleaks"):
        scan(repo, executable="globex-nonexistent-secret-scanner")


def test_source_archive_is_scanned(repo):
    secret = secrets.token_urlsafe(24)
    data = f"password: {secret}\n".encode()
    with tarfile.open(repo / "source.tar.gz", "w:gz") as archive:
        item = tarfile.TarInfo("config/application.yaml")
        item.size = len(data)
        archive.addfile(item, io.BytesIO(data))
    report = scan(repo)
    assert any("source.tar.gz!config/application.yaml" in r["file"] for r in report["findings"])
    assert secret not in json.dumps(report)


def test_local_gitignore_rejects_private_files_without_hiding_example():
    names = [".env.production", "frontend/.env.local", "certs/server.key", "data/.secrets/key"]
    for name in names:
        result = subprocess.run(["git", "check-ignore", "--no-index", "-q", name], cwd=PROJECT_ROOT)
        assert result.returncode == 0
    result = subprocess.run(["git", "check-ignore", "--no-index", "-q", ".env.example"], cwd=PROJECT_ROOT)
    assert result.returncode == 1
