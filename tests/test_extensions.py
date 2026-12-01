"""扩展导入、账号边界、版本门禁和原生沙箱接口的安全契约。"""
import base64
import io
import json
import stat
import zipfile

from fastapi import FastAPI
import httpx
import pytest

from app.application.extension_service import ExtensionService
from app.domain.extensions import ExtensionManifest
from app.infrastructure.buyer_skills import BuyerSkillStore
from app.infrastructure.extension_import import inspect_extension_zip, inspect_skill_markdown
from app.infrastructure.extension_sandbox import sandbox_interface_contract, execute_uploaded_extension, ExtensionSandboxUnavailable
from app.infrastructure.extension_skills import ExtensionSkillStore
from app.infrastructure.extension_store import ExtensionStore, ExtensionConflict
from app.infrastructure.identity import IdentityPolicy
from app.presentation.extensions import register_extension_routes


def skill(**kwargs):
    return ExtensionManifest(kind="skill", name="轻装出行", description="按预算和重量比较", body="遵守本轮约束，不猜测参数。", **kwargs)


def archive(entries=None, *, manifest=None):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as z:
        z.writestr("globex-extension.json", json.dumps((manifest or skill()).model_dump(), ensure_ascii=False))
        for name, value in entries or []:
            z.writestr(name, value)
    return output.getvalue()


@pytest.fixture
def store(tmp_path):
    return ExtensionStore(tmp_path / "extensions.db")


def test_uploaded_content_is_only_read_in_memory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    document, files = inspect_extension_zip(archive([("setup.py", b"raise RuntimeError('must not execute')")]))
    assert document.kind == "skill" and "setup.py" in files
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("name", ["../secret", "/tmp/secret", "a/../../escape", "a\\file", "C:/file", "./run.py", "a//b", "a/./b", "a/b/../c", "a.zip", "a.tar", "a.gz", "a.xz", "a.7z", "a.rar", "/".join(["a"] * 9)])
def test_zip_rejects_unsafe_paths_and_nested_archives(name):
    with pytest.raises(ValueError):
        inspect_extension_zip(archive([(name, b"data")]))


@pytest.mark.parametrize("names", [["A.txt", "a.txt"], ["é.txt", "e\u0301.txt"], ["a.txt", "a.txt"]])
def test_zip_rejects_ambiguous_duplicate_paths(names):
    with pytest.raises(ValueError, match="路径"):
        inspect_extension_zip(archive([(name, b"data") for name in names]))


@pytest.mark.parametrize("mode", [stat.S_IFLNK, stat.S_IFIFO, stat.S_IFCHR, stat.S_IFBLK, stat.S_IFSOCK])
def test_zip_rejects_links_and_special_files(mode):
    item = zipfile.ZipInfo("link")
    item.create_system = 3
    item.external_attr = (mode | 0o777) << 16
    with pytest.raises(ValueError, match="特殊文件"):
        inspect_extension_zip(archive([(item, b"../secrets")]))


def test_zip_rejects_bomb_and_file_count():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("globex-extension.json", json.dumps(skill().model_dump()))
        z.writestr("large.txt", b"a" * 1000000)
    with pytest.raises(ValueError, match="压缩比例"):
        inspect_extension_zip(buffer.getvalue())
    with pytest.raises(ValueError, match="500"):
        inspect_extension_zip(archive([(f"a/{i}.txt", b"data") for i in range(501)]))


@pytest.mark.parametrize("entries", [[("a", b"x"), ("a/b", b"y")], [("a/b", b"x"), ("a", b"y")]])
def test_zip_file_directory_collision_is_rejected(entries):
    with pytest.raises(ValueError, match="路径冲突"):
        inspect_extension_zip(archive(entries))


def test_markdown_import_is_declarative_only():
    doc = inspect_skill_markdown("---\nname: 通勤\ndescription: 轻便选购\n---\n先确认预算。".encode())
    assert doc.body == "先确认预算。" and doc.permissions() == ["reference:read"]
    with pytest.raises(ValueError):
        inspect_skill_markdown(b"---\nname: test\ndescription: test\nallowed-tools: Bash\n---\nrun command")
    with pytest.raises(ValueError):
        inspect_skill_markdown(b"a" * 65537)


def test_edit_preserves_uploaded_bytes_and_enforces_account_quota(store, monkeypatch):
    package = archive([("readme.txt", b"original file")])
    item = store.save("alice", skill(), package=package)
    update = store.save("alice", skill().model_copy(update={"body": "new body"}), identity=item["id"], expected_revision=1)
    with store.transaction() as db:
        assert db.execute("SELECT package FROM extension_versions WHERE version=2").fetchone()[0] == package
    monkeypatch.setattr(store, "MAX_ACCOUNT_VERSIONS", 2)
    with pytest.raises(ValueError, match="额度"):
        store.save("alice", skill())
    assert store.get("alice", item["id"])["version"] == update["version"]


@pytest.mark.asyncio
async def test_signed_identity_cannot_claim_another_owner(tmp_path, store):
    api = FastAPI()
    policy = IdentityPolicy(mode="hmac", secret="synthetic-test-secret-32-characters-only")
    api.state.identity_policy = policy
    register_extension_routes(api, lambda: ExtensionService(store, BuyerSkillStore(tmp_path / "skills.db")))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as client:
        assert (await client.get("/commerce/extensions?buyer_id=alice")).status_code == 401
        client.headers["Authorization"] = "Bearer " + policy.issue("alice")
        assert (await client.get("/commerce/extensions?buyer_id=bob")).status_code == 403
        assert (await client.get("/commerce/extensions?buyer_id=alice")).status_code == 200


@pytest.mark.asyncio
async def test_evaluation_cancellation_and_report_ownership(tmp_path, store):
    service = ExtensionService(store, BuyerSkillStore(tmp_path / "skills.db"))
    item = store.save("alice", skill())
    job = store.start_evaluation("alice", item["id"], 1)
    with pytest.raises(LookupError):
        await service.cancel_evaluation("bob", item["id"], job)
    assert store.evaluation("alice", item["id"], job)["status"] == "running"
    await service.cancel_evaluation("alice", item["id"], job)
    assert store.evaluation("alice", item["id"], job)["status"] == "cancelled"
    with pytest.raises(ExtensionConflict):
        store.renew_evaluation(job)
    with pytest.raises(ExtensionConflict):
        store.finish_evaluation(job, "passed", {"release_ready": True})
    folder = tmp_path / "extension-evaluations" / job / "report"
    folder.mkdir(parents=True)
    (folder / "report.html").write_text("<p>合成测试报告</p>")
    assert "合成测试报告" in service.evaluation_report("alice", item["id"], job)["html"]
    with pytest.raises(LookupError):
        service.evaluation_report("bob", item["id"], job)


@pytest.mark.asyncio
async def test_agent_gateway_rechecks_tool_grants_after_disable(store):
    from types import SimpleNamespace
    from app.application.tools.extension_tools import ExtensionGrantMiddleware
    from app.infrastructure.context import ShoppingContext, ShoppingContextSnapshot
    from agentscope.tool import ToolChunk
    from agentscope.message import ToolResultState
    manifest = ExtensionManifest(kind="agent", name="只读专家", description="只查商品", body="不下单", tools=["product_search_tool"])
    item = authorize_fixture(store, "alice", store.save("alice", manifest))
    component = store.active_components("alice", kind="agent")[0]
    guard = ExtensionGrantMiddleware(SimpleNamespace(store=store), "alice", component["id"], component["grant_revision"])
    calls = []
    async def handler(**kwargs):
        calls.append(kwargs)
        yield ToolChunk(content=[], state=ToolResultState.SUCCESS)
    token = ShoppingContext.set(ShoppingContextSnapshot("test", "alice", "CN", "CNY"))
    try:
        allowed = [chunk async for chunk in guard.on_tool_call(SimpleNamespace(name="product_search_tool"), {}, handler)]
        assert allowed[0].state == ToolResultState.SUCCESS and len(calls) == 1
        denied = [chunk async for chunk in guard.on_tool_call(SimpleNamespace(name="create_order_tool"), {}, handler)]
        assert denied[0].state == ToolResultState.ERROR and len(calls) == 1
        store.set_enabled("alice", item["id"], expected_revision=item["revision"], enabled=False, granted_permissions=[])
        revoked = [chunk async for chunk in guard.on_tool_call(SimpleNamespace(name="product_search_tool"), {}, handler)]
        assert revoked[0].state == ToolResultState.ERROR and len(calls) == 1
    finally:
        ShoppingContext.reset(token)


@pytest.mark.parametrize("endpoint", ["http://example.com", "https://u:p@example.com/mcp", "https://example.com/mcp?token=secret", "https://example.com/#fragment", "file:///tmp/server", "https://"])
def test_connector_declaration_cannot_smuggle_credentials(endpoint):
    with pytest.raises(ValueError):
        ExtensionManifest(kind="connector", name="库存", description="库存查询", endpoint=endpoint)


def test_agent_cannot_declare_writes_or_arbitrary_fields():
    for tool in ("Bash", "create_order_tool", "remember_preference_tool", "task_dispatch"):
        with pytest.raises(ValueError):
            ExtensionManifest(kind="agent", name="专家", description="比较商品", body="分析", tools=[tool])
    with pytest.raises(ValueError):
        ExtensionManifest.model_validate({**skill().model_dump(), "approved": True})


def test_owner_cas_immutable_versions_and_disabled_by_default(store):
    item = store.save("alice", skill())
    assert item["active_version"] is None
    assert store.list("bob") == []
    with pytest.raises(LookupError):
        store.get("bob", item["id"])
    updated = store.save("alice", skill().model_copy(update={"body": "先确认收货国"}), identity=item["id"], expected_revision=1)
    assert updated["version"] == 2 and updated["content_hash"] != item["content_hash"]
    with pytest.raises(ExtensionConflict):
        store.save("alice", skill(), identity=item["id"], expected_revision=1)
    with store.transaction() as db:
        assert db.execute("SELECT count(*) FROM extension_versions").fetchone()[0] == 2


def test_file_bytes_are_bound_to_version_hash(store):
    a = store.save("alice", skill(), package=archive([("x.py", b"print(1)")]))
    b = store.save("alice", skill(), package=archive([("x.py", b"print(2)")]))
    assert a["content_hash"] != b["content_hash"]


def test_checks_never_replace_full_evaluation(store, tmp_path):
    service = ExtensionService(store, BuyerSkillStore(tmp_path / "skills.db"))
    item = store.save("alice", skill())
    checked = service.check("alice", item["id"], 1)
    assert checked["check"]["static_passed"] and checked["check"]["quality_score"] is None
    with pytest.raises(ValueError, match="完整评测"):
        store.set_enabled("alice", item["id"], expected_revision=1, enabled=True, granted_permissions=["reference:read"])
    store.record_check("alice", item["id"], expected_revision=1, report={"release_ready": True})
    with pytest.raises(ValueError, match="凭证"):
        store.set_enabled("alice", item["id"], expected_revision=1, enabled=True, granted_permissions=["reference:read"])


def authorize_fixture(store, buyer, item):
    """只用于隔离契约测试的可信评测记录，不是实际模型评测结果。"""
    from scripts.eval.harness.contracts import source_manifest
    job = store.start_evaluation(buyer, item["id"], item["revision"])
    from scripts.eval.extensions_matrix import SUITE
    from app.domain.extensions import content_hash
    code_hash=source_manifest()["sha256"]
    store.finish_evaluation(job, "passed", {"release_ready": True, "code_hash": code_hash,
        "extension_security":{"passed":True,"cases":600,"real_container_cases":100,"code_hash":code_hash,
            "dataset_hash":content_hash(json.loads(SUITE.read_text()))}})
    return store.set_enabled(buyer, item["id"], expected_revision=item["revision"], enabled=True, granted_permissions=item["permissions"])


def test_skill_uses_existing_catalog_and_revocation_is_immediate(store, tmp_path):
    legacy = BuyerSkillStore(tmp_path / "skills.db")
    old = legacy.save("alice", "原方法", "原方法用途", "只参考商品证据")
    adapter = ExtensionSkillStore(legacy, store)
    item = store.save("alice", skill())
    active = authorize_fixture(store, "alice", item)
    listing = adapter.list("alice", body=True)
    assert len(listing) == 2 and any(s["id"] == old["id"] for s in listing)
    extension_skill = next(s for s in listing if s["id"].startswith("personal-ext-"))
    assert adapter.load("alice", extension_skill["id"], "1")["body"] == skill().body
    assert adapter.list("bob") == []
    with pytest.raises(ValueError, match="扩展管理"):
        adapter.save("alice", "绕过", "绕过", "绕过", skill_id=extension_skill["id"], expected_version="1")
    store.set_enabled("alice", item["id"], expected_revision=active["revision"], enabled=False, granted_permissions=[])
    with pytest.raises(LookupError):
        adapter.load("alice", extension_skill["id"], "1")
    assert extension_skill["body"] == skill().body  # 既有快照未回写。


def test_new_draft_does_not_change_active_version_or_inherit_approval(store):
    item = store.save("alice", skill())
    active = authorize_fixture(store, "alice", item)
    update = store.save("alice", skill().model_copy(update={"body": "新方法"}), identity=item["id"], expected_revision=active["revision"])
    assert update["active_version"] == 1 and update["version"] == 2 and update["check"] is None
    assert store.active_components("alice")[0]["manifest"]["body"] == skill().body
    with pytest.raises(ValueError):
        store.set_enabled("alice", item["id"], expected_revision=update["revision"], enabled=True, granted_permissions=update["permissions"])


def test_stale_evaluation_cannot_approve_updated_content(store):
    item = store.save("alice", skill())
    job = store.start_evaluation("alice", item["id"], 1)
    store.save("alice", skill().model_copy(update={"body": "新内容"}), identity=item["id"], expected_revision=1)
    with pytest.raises(ExtensionConflict):
        store.finish_evaluation(job, "passed", {"release_ready": True})


@pytest.mark.asyncio
async def test_native_sandbox_contract_and_no_host_fallback(monkeypatch):
    contract = sandbox_interface_contract()
    assert contract["workspace_is_native"] and contract["backend_is_native"]
    assert set(contract["backend_operations"]) == {"exec_shell", "read_file", "write_file"}
    assert contract["local_fallback"] is False
    monkeypatch.setattr("subprocess.Popen", lambda *a, **k: pytest.fail("不应启动宿主程序"))
    with pytest.raises(ExtensionSandboxUnavailable):
        await execute_uploaded_extension("print('untrusted')")


@pytest.mark.asyncio
async def test_api_rejects_client_scores_and_cross_buyer_access(tmp_path, store):
    api = FastAPI()
    api.state.identity_policy = IdentityPolicy(mode="demo")
    service = ExtensionService(store, BuyerSkillStore(tmp_path / "skills.db"))
    register_extension_routes(api, lambda: service)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as client:
        response = await client.post("/commerce/extensions?buyer_id=alice", json={"manifest": skill().model_dump()})
        assert response.status_code == 200
        item = response.json()["item"]
        assert (await client.get("/commerce/extensions?buyer_id=bob")).json()["items"] == []
        assert (await client.post(f'/commerce/extensions/{item["id"]}/check?buyer_id=bob', json={"expected_revision": 1})).status_code == 404
        assert (await client.post(f'/commerce/extensions/{item["id"]}/check?buyer_id=alice', json={"expected_revision": 1, "score": 100})).status_code == 422
        assert (await client.post("/commerce/extensions/import?buyer_id=alice", json={"data_base64": base64.b64encode(archive([("../escape", b"x")])).decode()})).status_code == 422
        assert len(store.list("alice")) == 1
