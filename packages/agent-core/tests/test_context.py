"""公共会话作用域的行为契约。"""
import asyncio
from dataclasses import asdict
import importlib

import pytest


@pytest.fixture
def api():
    try:
        return importlib.import_module("agent_core.context")
    except ModuleNotFoundError:
        class MissingContext:
            def __getattr__(self, name):
                pytest.fail("agent-core 尚未提供 CommerceContext 公共会话接口")
        return MissingContext()


def snapshot(api, **scope_values):
    values = dict(app_id="globex", workspace_id="store-1", principal_id="buyer-1", session_id="s-1")
    values.update(scope_values)
    return api.CommerceContextSnapshot(api.CommerceScope(**values), locale="zh-CN", currency="CNY")


def test_context_bind_restores_parent_even_after_exception(api):
    context = api.CommerceContext("globex")
    outer = snapshot(api)
    token = context.set(outer)
    try:
        with pytest.raises(ValueError), context.bind(snapshot(api, session_id="nested")):
            assert context.current_session_id() == "nested"
            raise ValueError("restore")
        assert context.current_session_id() == "s-1"
    finally:
        context.reset(token)
    assert context.current() is None
    assert context.current_session_id() == "anonymous"


def test_context_rejects_another_application(api):
    context = api.CommerceContext("voyager")
    with pytest.raises(ValueError, match="应用"):
        context.set(snapshot(api))
    assert context.current() is None


@pytest.mark.parametrize("field,value", [("app_id", "voyager"), ("workspace_id", "store-2"),
    ("principal_id", "buyer-2"), ("session_id", "s-2"), ("principal_type", "merchant"),
    ("roles", ("admin",))])
def test_current_for_never_reads_another_scope(api, field, value):
    context = api.CommerceContext("globex")
    current = snapshot(api)
    with context.bind(current):
        assert context.current_for(current.scope) == current
        with pytest.raises(PermissionError, match="作用域"):
            context.current_for(snapshot(api, **{field: value}).scope)


def test_different_apps_have_independent_contextvars(api):
    globex, voyager = api.CommerceContext("globex"), api.CommerceContext("voyager")
    with globex.bind(snapshot(api)):
        assert voyager.current() is None
        with voyager.bind(snapshot(api, app_id="voyager", principal_type="merchant")):
            assert globex.current().scope.app_id == "globex"
            assert voyager.current().scope.app_id == "voyager"


def test_concurrent_tasks_do_not_leak_and_fork_keeps_identity(api):
    context = api.CommerceContext("globex")

    async def run():
        ready, release = asyncio.Event(), asyncio.Event()

        async def other_session():
            with context.bind(snapshot(api, session_id="other", principal_id="other-buyer")):
                ready.set()
                await release.wait()
                assert context.current_session_id() == "other"

        with context.bind(snapshot(api)):
            context.update(attributes={"branch_id": "parent", "nested": {"value": 1}})
            child_snapshot = context.fork_snapshot(attributes={"branch_id": "child"})
            assert child_snapshot.scope == context.current().scope
            other = asyncio.create_task(other_session())
            await ready.wait()

            async def child():
                with context.bind(child_snapshot):
                    context.current().attributes["nested"]["value"] = 2
                    context.set_capability_digest("child-capability")
                    assert context.current().attributes["branch_id"] == "child"

            await asyncio.create_task(child())
            assert context.current().attributes["nested"]["value"] == 1
            assert context.current().capability_digest == ""
            assert context.current_session_id() == "s-1"
            release.set()
            await other
        assert context.current() is None

    asyncio.run(run())


def test_fork_cannot_override_scope(api):
    context = api.CommerceContext("globex")
    with context.bind(snapshot(api)):
        with pytest.raises(ValueError, match="作用域"):
            context.fork_snapshot(scope=snapshot(api, principal_id="another").scope)


def test_trusted_metadata_updates_preserve_scope_and_hide_runtime(api):
    context = api.CommerceContext("globex")
    extensions = [{"id": "skill-1", "nested": {"version": "v1"}}]
    with context.bind(snapshot(api)):
        context.set_extensions(extensions)
        extensions[0]["nested"]["version"] = "mutated"
        context.set_model({"profile_id": "model-1"}, {"api_key": "do-not-print"})
        context.set_prompt_assignment({"version_id": "v1", "variant": "a",
            "deployment_id": "d1", "document": {"system": "固定提示词"}})
        context.set_skill_catalog_mode("append_only")
        context.set_session_fence(12)
        context.set_capability_digest("digest")
        current = context.current()
        assert current.scope == snapshot(api).scope
        assert current.extension_snapshot[0]["nested"]["version"] == "v1"
        assert current.model_snapshot == {"profile_id": "model-1"}
        assert current.model_runtime["api_key"] == "do-not-print"
        assert "do-not-print" not in repr(current)
        assert current.prompt_version == "v1" and "固定提示词" in current.prompt_document_json
        assert current.skill_catalog_mode == "append_only"
        assert current.session_fence == 12 and current.capability_digest == "digest"
        assert asdict(current)["scope"]["workspace_id"] == "store-1"


@pytest.mark.parametrize("method,args,error", [("set_extensions", ([],), RuntimeError),
    ("set_model", ({}, {}), RuntimeError), ("set_skill_catalog_mode", ("legacy",), ValueError),
    ("set_session_fence", (1,), RuntimeError), ("set_prompt_assignment", ({},), RuntimeError),
    ("set_capability_digest", ("x",), RuntimeError)])
def test_metadata_requires_host_bound_context(api, method, args, error):
    with pytest.raises(error):
        getattr(api.CommerceContext("globex"), method)(*args)


def test_context_update_cannot_replace_scope(api):
    context = api.CommerceContext("globex")
    with context.bind(snapshot(api)):
        with pytest.raises(ValueError, match="作用域"):
            context.update(scope=snapshot(api, workspace_id="another").scope)


def test_scope_requires_explicit_identity(api):
    with pytest.raises(ValueError, match="workspace_id"):
        api.CommerceScope(app_id="globex", workspace_id="", principal_id="buyer", session_id="s")
