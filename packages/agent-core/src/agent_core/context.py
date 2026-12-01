"""与产品领域无关的可信会话作用域和任务级上下文。

宿主负责校验身份并创建作用域；模型入参不能创建或切换作用域。
产品可以保留自己的 dataclass 快照，只需提供 ``scope`` 属性和所用元数据。
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, Token
from copy import deepcopy
from dataclasses import dataclass, field, is_dataclass, replace
import json
from typing import Any, Iterator


@dataclass(frozen=True)
class CommerceScope:
    app_id: str
    workspace_id: str
    principal_id: str
    session_id: str
    principal_type: str = "user"
    roles: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("app_id", "workspace_id", "principal_id", "session_id", "principal_type"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"可信作用域缺少 {name}")
        object.__setattr__(self, "roles", tuple(self.roles))


@dataclass(frozen=True)
class CommerceContextSnapshot:
    scope: CommerceScope
    locale: str = "zh-CN"
    currency: str = "CNY"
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
    # run、branch、业务偏好等产品扩展不进入公共固定字段。
    attributes: dict[str, Any] = field(default_factory=dict, repr=False)


class CommerceContext:
    """每个宿主实例持有独立 ContextVar；异步子任务原生继承且隔离更新。"""

    def __init__(self, app_id: str) -> None:
        if not isinstance(app_id, str) or not app_id.strip():
            raise ValueError("上下文需要明确应用标识")
        self.app_id = app_id
        self._snapshot: ContextVar[Any | None] = ContextVar(f"agent_core_commerce_context:{app_id}", default=None)

    def set(self, snapshot: Any) -> Token:
        if not is_dataclass(snapshot) or not isinstance(getattr(snapshot, "scope", None), CommerceScope):
            raise TypeError("上下文快照必须提供可信 CommerceScope")
        if snapshot.scope.app_id != self.app_id:
            raise ValueError("不能绑定其他应用的会话上下文")
        return self._snapshot.set(snapshot)

    def reset(self, token: Token) -> None:
        self._snapshot.reset(token)

    def current(self) -> Any | None:
        return self._snapshot.get()

    def current_session_id(self) -> str:
        snapshot = self.current()
        return snapshot.scope.session_id if snapshot is not None else "anonymous"

    def current_for(self, scope: CommerceScope) -> Any:
        snapshot = self.current()
        if snapshot is None or snapshot.scope != scope:
            raise PermissionError("当前会话与请求的可信作用域不一致")
        return snapshot

    @contextmanager
    def bind(self, snapshot: Any) -> Iterator[Any]:
        token = self.set(snapshot)
        try:
            yield snapshot
        finally:
            self.reset(token)

    def _required(self, message: str = "操作需要当前会话上下文") -> Any:
        snapshot = self.current()
        if snapshot is None:
            raise RuntimeError(message)
        return snapshot

    def update(self, **changes: Any) -> None:
        snapshot = self._required()
        if "scope" in changes and changes["scope"] != snapshot.scope:
            raise ValueError("元数据更新不能切换可信作用域")
        updated = replace(snapshot, **changes)
        if updated.scope != snapshot.scope:
            raise ValueError("元数据更新不能切换可信作用域")
        self.set(updated)

    def fork_snapshot(self, **changes: Any) -> Any:
        """子任务得到独立元数据副本，不允许经 fork 越过身份边界。"""
        snapshot = self._required()
        if "scope" in changes and changes["scope"] != snapshot.scope:
            raise ValueError("子任务不能覆盖可信作用域")
        attributes = changes.pop("attributes", None)
        if attributes is not None:
            changes["attributes"] = {**deepcopy(snapshot.attributes), **deepcopy(attributes)}
        forked = replace(deepcopy(snapshot), **changes)
        if forked.scope != snapshot.scope:
            raise ValueError("子任务不能覆盖可信作用域")
        return forked

    def set_extensions(self, items: Any) -> None:
        self._required("扩展绑定需要可信上下文")
        self.update(extension_snapshot=tuple(deepcopy(items)))

    def set_model(self, snapshot: dict, runtime: dict) -> None:
        self._required("模型绑定需要当前会话上下文")
        self.update(model_snapshot=snapshot, model_runtime=runtime)

    def set_skill_catalog_mode(self, mode: str) -> None:
        if self.current() is None or mode not in {"legacy", "append_only"}:
            raise ValueError("Skill 注入模式或会话上下文无效")
        self.update(skill_catalog_mode=mode)

    def set_session_fence(self, fence: int) -> None:
        self._required("不能为缺少当前上下文的会话设置 fence")
        self.update(session_fence=fence)

    def set_prompt_assignment(self, assignment: dict) -> None:
        self._required("Prompt 分组需要当前会话上下文")
        self.update(prompt_version=assignment["version_id"], prompt_variant=assignment["variant"],
            prompt_deployment_id=assignment["deployment_id"],
            prompt_document_json=json.dumps(assignment["document"], ensure_ascii=False))

    def set_capability_digest(self, digest: str) -> None:
        self._required("能力版本绑定需要当前会话上下文")
        self.update(capability_digest=digest)
