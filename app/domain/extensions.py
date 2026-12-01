"""私有扩展的声明式合同；包内容不能决定执行权限或运行时配置。"""
from __future__ import annotations

import hashlib
import json
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

ExtensionKind = Literal["plugin", "skill", "connector", "agent"]
READ_TOOLS = frozenset({"product_search_tool", "category_insight_tool", "read_category_evidence", "conversation_fact_lookup"})


class ScriptExample(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: dict = Field(default_factory=dict)
    expected: dict


class SkillScript(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    entrypoint: str = Field(min_length=4, max_length=200)
    description: str = Field(min_length=1, max_length=300)
    examples: list[ScriptExample] = Field(min_length=1, max_length=5)

    @model_validator(mode="after")
    def validate_script(self):
        parts = self.entrypoint.split("/")
        if (any(p in {"", ".", ".."} for p in parts) or "\\" in self.entrypoint
                or ":" in self.entrypoint or not self.entrypoint.endswith(".py")
                or any(ord(c) < 32 for c in self.entrypoint)):
            raise ValueError("脚本入口必须是包内相对路径的 Python 文件")
        if len(json.dumps([e.model_dump() for e in self.examples]).encode()) > 16000:
            raise ValueError("脚本示例总大小不能超过 16 KiB")
        return self


class AgentBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=150)
    version: str = Field(pattern=r"^[0-9]+$")
    content_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class AgentOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    context: Literal["fresh", "fork"] = "fresh"
    max_turns: int = Field(default=4, ge=1, le=8)
    timeout_seconds: int = Field(default=120, ge=10, le=180)
    model_profile: str = Field(default="", max_length=100)
    model_revision: int | None = Field(default=None, ge=1)
    model_window: str | None = Field(default=None, max_length=100)
    model_thinking: str | None = Field(default=None, max_length=40)
    @model_validator(mode="after")
    def pinned_model(self):
        if self.model_profile and (self.model_revision is None or not self.model_window):
            raise ValueError("指定模型需要选择精确版本和上下文窗口")
        return self

    skills: list[AgentBinding] = Field(default_factory=list, max_length=8)
    connectors: list[AgentBinding] = Field(default_factory=list, max_length=4)


def content_hash(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class ExtensionManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    schema_version: Literal[1] = 1
    kind: ExtensionKind
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=400)
    tags: list[str] = Field(default_factory=list, max_length=8)
    body: str = Field(default="", max_length=12000)
    tools: list[str] = Field(default_factory=list, max_length=3)
    endpoint: str = Field(default="", max_length=500)
    transport: Literal["streamable_http", "stdio"] = "streamable_http"
    entrypoint: str = Field(default="", max_length=200)
    scripts: list[SkillScript] = Field(default_factory=list, max_length=8)
    agent: AgentOptions | None = None
    license: str = Field(default="", max_length=100)
    homepage: str = Field(default="", max_length=500)
    components: list["ExtensionManifest"] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def validate_component(self):
        if self.agent is not None and self.kind != "agent":
            raise ValueError("只有智能体可以设置角色配置")
        if self.homepage and not self.homepage.startswith("https://"):
            raise ValueError("来源链接需要 HTTPS")
        if self.scripts and self.kind != "skill":
            raise ValueError("只有 Skill 可以声明隔离脚本")
        if len({s.id for s in self.scripts}) != len(self.scripts):
            raise ValueError("脚本标识不能重复")
        if any(not tag or len(tag) > 32 for tag in self.tags):
            raise ValueError("标签需要 1–32 个字符")
        if len(set(self.tags)) != len(self.tags) or len(set(self.tools)) != len(self.tools):
            raise ValueError("标签或工具不能重复")
        if not set(self.tools) <= READ_TOOLS:
            raise ValueError("专家只能申请平台提供的只读选购工具")
        if self.kind in {"skill", "agent"} and not self.body:
            raise ValueError("技能和智能体需要填写方法与约束")
        if self.kind != "agent" and self.tools:
            raise ValueError("仅智能体可以申请工具；Skill 不能改变工具权限")
        if self.kind == "plugin":
            if not self.components or any(c.kind == "plugin" for c in self.components):
                raise ValueError("插件需包含组件，不能嵌套插件")
            keys = [(c.kind, c.name.casefold()) for c in self.components]
            if len(set(keys)) != len(keys):
                raise ValueError("插件内同类组件名称不能重复")
        elif self.components:
            raise ValueError("只有插件可以包含组件")
        if self.kind == "connector":
            if self.transport == "streamable_http":
                parsed = urlsplit(self.endpoint)
                if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.fragment or parsed.query:
                    raise ValueError("连接器需提供无凭据、无查询参数的 HTTPS 地址")
                if self.entrypoint:
                    raise ValueError("远程连接器不能包含启动命令")
            elif not self.entrypoint or self.endpoint:
                raise ValueError("stdio 连接器需要包内入口，不允许填写远程地址")
        elif self.endpoint or self.entrypoint or self.transport != "streamable_http":
            raise ValueError("只有连接器可以声明服务地址或程序入口")
        return self

    def permissions(self) -> list[str]:
        if self.kind == "plugin":
            return sorted({p for c in self.components for p in c.permissions()})
        if self.kind == "skill":
            return ["reference:read", "sandbox:execute"] if self.scripts else ["reference:read"]
        if self.kind == "agent":
            return ["model:invoke", *["tool:" + name for name in sorted(self.tools)]]
        return ["network:" + str(urlsplit(self.endpoint).hostname)] if self.transport == "streamable_http" else ["sandbox:execute"]
