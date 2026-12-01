"""上下文命名迁移不能改变购物会话和旧快照语义。"""
from dataclasses import asdict
from types import SimpleNamespace

import pytest

from app.infrastructure import context as module


def commerce_api():
    assert hasattr(module, "CommerceContext"), "正式入口必须迁移为 CommerceContext"
    assert hasattr(module, "CommerceContextSnapshot"), "正式快照入口必须迁移为 CommerceContextSnapshot"
    return module.CommerceContext, module.CommerceContextSnapshot


def test_legacy_imports_share_same_runtime_context():
    context, snapshot_type = commerce_api()
    assert module.ShoppingContext is context
    assert module.ShoppingContextSnapshot is snapshot_type
    old = module.ShoppingContextSnapshot("session", "buyer", "zh-CN", "CNY", ("plastic",), session_fence=7)
    token = module.ShoppingContext.set(old)
    try:
        assert context.current() == old
        assert context.current_session_id() == "session"
        assert context.current().scope.app_id == "globex"
        assert context.current().scope.principal_id == "buyer"
        assert context.current().excluded_material_tags == ("plastic",)
        assert context.current().session_fence == 7
    finally:
        context.reset(token)


def test_old_checkpoint_fields_round_trip_without_schema_change():
    context, snapshot_type = commerce_api()
    checkpoint = dict(shopping_session_id="session", buyer_id="buyer", locale="en-US", currency="USD",
        prompt_version="v1", model_snapshot={"profile_id": "qwen"}, attachment_ids=("image-1",))
    snapshot = snapshot_type(**checkpoint)
    assert snapshot_type(**asdict(snapshot)) == snapshot
    token = context.set(snapshot)
    try:
        context.set_excluded_material_tags(["plastic", "plastic", "latex"])
        context.set_session_fence(8)
        assert context.current().excluded_material_tags == ("plastic", "latex")
        assert context.current().model_snapshot == {"profile_id": "qwen"}
        assert context.current().attachment_ids == ("image-1",)
    finally:
        context.reset(token)


def test_globex_facade_uses_shared_core_implementation():
    context, snapshot_type = commerce_api()
    from agent_core.context import CommerceContext as CoreContext
    assert isinstance(context.runtime, CoreContext)
    with context.bind(snapshot_type("session", "buyer", "zh-CN", "CNY")):
        with pytest.raises(PermissionError):
            from agent_core.context import CommerceScope
            context.current_for(CommerceScope("globex", "default", "another", "session", principal_type="buyer"))
    assert context.current() is None


@pytest.mark.parametrize("method", ["update", "fork_snapshot"])
@pytest.mark.parametrize("changes", [{"buyer_id": "another"}, {"workspace_id": "another"},
    {"shopping_session_id": "another"}, {"roles": ("admin",)}])
def test_metadata_cannot_change_identity_via_legacy_fields(method, changes):
    context, snapshot_type = commerce_api()
    with context.bind(snapshot_type("session", "buyer", "zh-CN", "CNY")):
        with pytest.raises(ValueError, match="作用域"):
            getattr(context, method)(**changes)
        assert context.current().buyer_id == "buyer"
        assert context.current_session_id() == "session"


def test_legacy_model_only_object_keeps_runtime_without_inventing_buyer():
    context, _ = commerce_api()
    runtime = {"model_id": "model-1", "api_key": "fixture-key"}
    token = context.set(SimpleNamespace(model_runtime=runtime))
    try:
        current = context.current()
        assert current.model_runtime is runtime
        assert current.scope.principal_type == 'model_only'
        assert current.scope.roles == ()
        assert not getattr(current, 'buyer_id', None)
        assert context.current_session_id() == 'anonymous'
        assert 'fixture-key' not in repr(current)
        from agent_core.context import CommerceScope
        with pytest.raises(PermissionError):
            context.current_for(CommerceScope('globex','default','buyer','session',principal_type='buyer'))
    finally:
        context.reset(token)
    assert context.current() is None


def test_legacy_complete_identity_object_uses_product_snapshot():
    context, snapshot_type = commerce_api()
    old = SimpleNamespace(shopping_session_id='session', buyer_id='buyer', locale='zh-CN',
        currency='CNY', model_runtime={'model_id':'legacy'})
    token = context.set(old)
    try:
        assert isinstance(context.current(), snapshot_type)
        assert context.current().scope.principal_id == 'buyer'
        assert context.current().scope.principal_type == 'buyer'
        assert context.current().model_runtime is old.model_runtime
    finally:
        context.reset(token)


def test_partial_legacy_identity_does_not_become_a_buyer_context():
    context, _ = commerce_api()
    with pytest.raises(TypeError):
        context.set(SimpleNamespace(buyer_id='buyer',model_runtime={}))
    assert context.current() is None
