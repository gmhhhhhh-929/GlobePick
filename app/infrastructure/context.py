# -*- coding: utf-8 -*-
"""Globex 的 CommerceContext 适配器，旧会话快照和导入继续可读。"""
from __future__ import annotations

from dataclasses import dataclass, field, fields, is_dataclass

from agent_core.context import (
    CommerceContext as CoreCommerceContext,
    CommerceContextSnapshot as CoreCommerceContextSnapshot,
    CommerceScope,
)


@dataclass(frozen=True)
class CommerceContextSnapshot:
    # 保留原位置参数和持久化字段；商品购物语义属于 Globex 适配层。
    shopping_session_id: str
    buyer_id: str
    locale: str
    currency: str
    excluded_material_tags: tuple[str, ...] = ()
    session_fence: int = 0
    prompt_version: str = ""
    prompt_variant: str = ""
    prompt_deployment_id: str = ""
    capability_digest: str = ""
    skill_catalog_mode: str = "legacy"
    prompt_document_json: str = field(default="", repr=False)
    extension_snapshot: tuple[dict, ...] | None = None
    model_snapshot: dict | None = None
    model_runtime: dict | None = field(default=None, repr=False)
    attachment_ids: tuple[str, ...] = ()
    workspace_id: str = "default"
    roles: tuple[str, ...] = ()
    attributes: dict = field(default_factory=dict, repr=False)

    @property
    def scope(self) -> CommerceScope:
        return CommerceScope("globex", self.workspace_id, self.buyer_id,
            self.shopping_session_id, principal_type="buyer", roles=self.roles)


class CommerceContext:
    # facade 保留产品内原静态调用形式，执行机制来自学员可编辑的 agent-core。
    runtime = CoreCommerceContext("globex")
    reset = staticmethod(runtime.reset)
    current = staticmethod(runtime.current)
    current_session_id = staticmethod(runtime.current_session_id)
    current_for = staticmethod(runtime.current_for)
    bind = staticmethod(runtime.bind)
    update = staticmethod(runtime.update)
    fork_snapshot = staticmethod(runtime.fork_snapshot)
    set_extensions = staticmethod(runtime.set_extensions)
    set_model = staticmethod(runtime.set_model)
    set_skill_catalog_mode = staticmethod(runtime.set_skill_catalog_mode)
    set_session_fence = staticmethod(runtime.set_session_fence)
    set_prompt_assignment = staticmethod(runtime.set_prompt_assignment)
    set_capability_digest = staticmethod(runtime.set_capability_digest)

    @staticmethod
    def set(snapshot):
        if is_dataclass(snapshot):
            return CommerceContext.runtime.set(snapshot)
        # 旧宿主可只用一个普通对象临时绑定模型配置。规范化由产品适配层完成，
        # 公共底座仍只接受带 CommerceScope 的 dataclass。
        try:
            values = vars(snapshot)
        except TypeError:
            raise TypeError("旧上下文必须提供明确的模型配置或完整会话身份") from None
        if 'scope' in values:
            # 外部声明的 scope 不能借兼容路径绕过公共严格合同。
            return CommerceContext.runtime.set(snapshot)
        identity = {'shopping_session_id', 'buyer_id', 'locale', 'currency'}
        if identity <= values.keys():
            names = {item.name for item in fields(CommerceContextSnapshot)}
            normalized = CommerceContextSnapshot(**{key: value for key, value in values.items() if key in names})
        elif identity & values.keys() or 'model_runtime' not in values:
            raise TypeError("旧上下文必须提供完整会话身份；模型配置不构成买家身份")
        else:
            names = {item.name for item in fields(CoreCommerceContextSnapshot)} - {'scope'}
            normalized = CoreCommerceContextSnapshot(
                CommerceScope('globex', 'model-only', 'unbound', 'anonymous', principal_type='model_only'),
                **{key: value for key, value in values.items() if key in names},
            )
        return CommerceContext.runtime.set(normalized)

    @staticmethod
    def set_excluded_material_tags(tags: list[str]) -> None:
        if CommerceContext.current() is not None:
            CommerceContext.runtime.update(excluded_material_tags=tuple(dict.fromkeys(tags)))


# 仅用于读取旧插件、测试、checkpoint，不创建第二份 ContextVar。
ShoppingContext = CommerceContext
ShoppingContextSnapshot = CommerceContextSnapshot
