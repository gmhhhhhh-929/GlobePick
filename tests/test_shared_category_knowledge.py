"""买家公共知识接入：三字段、宿主身份、固定版本与演示隔离。"""
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest
from agentscope.message import ToolResultState
from agentscope.tool import FunctionTool

from app.application.agents.search_agent import SearchAgentFactory
from app.application.tools.category_insight_tool import build_category_insight_tool, build_read_category_evidence_tool
from app.infrastructure.context import CommerceContext, CommerceContextSnapshot
from app.infrastructure.eventbus import TradeEventBus
from app.infrastructure.rag.shared_category import SharedCategoryKnowledge, CategoryKnowledgeUnavailable
from app.infrastructure.settings import load_settings


def result(response):
    return json.loads(response.content[0].text)


class Service:
    def __init__(self, *, space="buyer-category", release="release-1", items=None):
        self.space, self.release = space, release
        self.items = [{"evidenceId": "evidence-1", "text": "候选方法", "decisionStatus": "NEEDS_CONTEXT"}] if items is None else items
        self.calls = []

    async def search(self, payload):
        self.calls.append(("search", payload))
        return {"items": self.items, "releaseId": self.release, "knowledgeSpace": self.space, "traceId": "trace-1"}

    async def read(self, payload):
        self.calls.append(("read", payload))
        return {"items": self.items, "releaseId": self.release, "knowledgeSpace": self.space,
                "evidenceCompleteness": {"complete": False, "missingDependencies": ["definition-1"]},
                "nextContinuation": "next-page"}


async def test_default_service_never_uses_local_fixture_even_if_it_was_supplied(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("正式模式不得降级演示知识")
    monkeypatch.setattr("app.application.tools.category_insight_tool.keyword_fallback_insights", forbidden)
    response = await build_category_insight_tool(object(), TradeEventBus(), fallback_knowledge_dir=tmp_path)("充电头怎么挑")
    assert response.state == ToolResultState.ERROR
    assert result(response)["error"]["code"] == "not_configured"


async def test_search_preserves_optional_three_filters_and_returns_fixed_evidence_ids():
    service = Service()
    tool = build_category_insight_tool(None, TradeEventBus(), service=service)
    response = await tool("充电头怎么挑", categoryId="electronics.mobile.power-adapters", platformCode="amazon", countryCode="DE")
    assert response.state == ToolResultState.SUCCESS
    assert service.calls == [("search", {"query": "充电头怎么挑", "topK": 3,
        "categoryId": "electronics.mobile.power-adapters", "platformCode": "amazon", "countryCode": "DE"})]
    data = result(response)
    assert data["releaseId"] == "release-1"
    assert data["insights"][0]["evidenceId"] == "evidence-1"
    assert data["insights"][0]["decisionStatus"] == "NEEDS_CONTEXT"
    assert data["requiresEvidenceRead"] is True


async def test_unknown_country_is_not_sent_as_global_or_inferred_from_question():
    service = Service(items=[])
    response = await build_category_insight_tool(None, TradeEventBus(), service=service)("充电头")
    assert service.calls == [("search", {"query": "充电头", "topK": 3})]
    assert result(response)["unanswerable"] is True


@pytest.mark.parametrize("space", ["seller-category", "", None])
async def test_search_rejects_non_buyer_evidence(space):
    response = await build_category_insight_tool(None, TradeEventBus(), service=Service(space=space))("充电头")
    assert response.state == ToolResultState.ERROR
    assert result(response)["insights"] == []


async def test_read_pins_release_and_preserves_missing_dependency_and_continuation():
    service = Service()
    response = await build_read_category_evidence_tool(service, TradeEventBus())(["evidence-1"], "release-1", "page-1")
    assert service.calls == [("read", {"evidenceIds": ["evidence-1"], "releaseId": "release-1", "continuation": "page-1"})]
    assert result(response)["evidenceCompleteness"]["complete"] is False
    assert result(response)["nextContinuation"] == "next-page"


@pytest.mark.parametrize("service", [Service(release="new-release"), Service(space="seller-category")])
async def test_read_rejects_switched_release_or_space(service):
    response = await build_read_category_evidence_tool(service, TradeEventBus())(["evidence-1"], "release-1")
    assert response.state == ToolResultState.ERROR
    assert result(response)["items"] == []


async def test_service_error_never_echoes_upstream_secret():
    class Broken:
        async def search(self, payload):
            raise ValueError("https://secret@example.test/token")
    response = await build_category_insight_tool(None, TradeEventBus(), service=Broken())("充电头")
    assert response.state == ToolResultState.ERROR
    assert "secret" not in response.content[0].text


def test_tool_schema_has_no_model_controlled_identity_or_extra_geography():
    search = FunctionTool(build_category_insight_tool(None, TradeEventBus()), is_read_only=True)
    read = FunctionTool(build_read_category_evidence_tool(None, TradeEventBus()), is_read_only=True)
    assert set(search.input_schema["properties"]) == {"question", "top_k", "categoryId", "platformCode", "countryCode"}
    assert set(read.input_schema["properties"]) == {"evidenceIds", "releaseId", "continuation"}
    assert search.input_schema["required"] == ["question"]


def test_both_tools_are_registered_read_only_and_approved_for_skills(tmp_path):
    from app.domain.extensions import READ_TOOLS
    from app.infrastructure.capability_registry import SKILL_TOOL_ALLOWLIST
    settings = replace(load_settings(require_llm_key=False), data_dir=tmp_path, category_knowledge_mode="shared")
    factory = SearchAgentFactory(settings, None, TradeEventBus(), None, None, None)
    tools = {tool.name: tool for tool in factory.build_tools()}
    for name in ("category_insight_tool", "read_category_evidence"):
        assert name in READ_TOOLS and name in SKILL_TOOL_ALLOWLIST
        assert tools[name].is_read_only is True


def sdk_settings():
    return SimpleNamespace(knowledge_service_url="https://knowledge.test", knowledge_buyer_token="synthetic-buyer-token",
                           knowledge_timeout_seconds=20)


async def test_sdk_tenant_comes_from_trusted_host_scope_and_client_is_closed():
    calls = []
    class Client:
        def __init__(self, **kwargs):
            calls.append(("init", kwargs))
        async def search(self, payload):
            calls.append(("search", payload)); return {"items": [], "knowledgeSpace": "buyer-category", "releaseId": "release-1"}
        async def aclose(self):
            calls.append(("close", None))
    service = SharedCategoryKnowledge(sdk_settings(), client_factory=Client)
    with CommerceContext.bind(CommerceContextSnapshot("session-1", "buyer-1", "zh-CN", "CNY", workspace_id="tenant-7")):
        await service.search({"query": "充电头"})
    assert calls == [("init", {"base_url": "https://knowledge.test", "token": "synthetic-buyer-token",
                              "tenant_id": "tenant-7", "timeout": 20}), ("search", {"query": "充电头"}), ("close", None)]


async def test_sdk_requires_buyer_identity_and_configured_service():
    service = SharedCategoryKnowledge(sdk_settings())
    with pytest.raises(CategoryKnowledgeUnavailable, match="买家会话"):
        await service.search({"query": "充电头"})
    settings = sdk_settings(); settings.knowledge_buyer_token = ""
    with CommerceContext.bind(CommerceContextSnapshot("session", "buyer", "zh-CN", "CNY")):
        with pytest.raises(CategoryKnowledgeUnavailable, match="尚未配置"):
            await SharedCategoryKnowledge(settings).search({"query": "充电头"})


async def test_sdk_failure_is_sanitized_and_client_closed():
    from knowledge.sdk import KnowledgeClientError
    closed = []
    class Client:
        def __init__(self, **kwargs): pass
        async def search(self, payload):
            raise KnowledgeClientError("not_ready", "secret upstream body", 503, {})
        async def aclose(self): closed.append(True)
    with CommerceContext.bind(CommerceContextSnapshot("session", "buyer", "zh-CN", "CNY")):
        with pytest.raises(CategoryKnowledgeUnavailable) as error:
            await SharedCategoryKnowledge(sdk_settings(), client_factory=Client).search({"query": "充电头"})
    assert "secret" not in str(error.value)
    assert error.value.code == "not_ready" and closed == [True]


async def test_continuation_requires_same_session_and_preceding_page(monkeypatch):
    service = SharedCategoryKnowledge(sdk_settings())
    calls = []
    async def call(method, payload):
        if method == "search":
            return {"items": [{"evidenceId": "evidence-1"}], "releaseId": "release-1", "knowledgeSpace": "buyer-category"}
        calls.append(payload)
        offset = 1 if payload.get("continuation") else 0
        return {"knowledgeSpace": "buyer-category", "releaseId": "release-1",
                "items": [{"paragraphId": f"p-{offset}", "text": f"正文 {offset}"}],
                "page": {"offset": offset, "end": offset + 1, "total": 2},
                "evidenceCompleteness": {"complete": False, "missingDependencies": [], "requiresPriorPages": offset > 0},
                "nextContinuation": None if payload.get("continuation") else "next-page"}
    monkeypatch.setattr(service, "_call", call)
    first = {"releaseId": "release-1", "evidenceIds": ["evidence-1"]}
    later = {**first, "continuation": "next-page"}
    with CommerceContext.bind(CommerceContextSnapshot("session-a", "buyer", "zh-CN", "CNY")):
        await service.search({"query": "充电头", "countryCode": "DE"})
        with pytest.raises(CategoryKnowledgeUnavailable, match="前一页"):
            await service.read(later)
        await service.read(first)
    with CommerceContext.bind(CommerceContextSnapshot("session-b", "buyer", "zh-CN", "CNY")):
        await service.search({"query": "充电头", "countryCode": "DE"})
        with pytest.raises(CategoryKnowledgeUnavailable, match="前一页"):
            await service.read(later)
    with CommerceContext.bind(CommerceContextSnapshot("session-a", "buyer", "zh-CN", "CNY")):
        final = await service.read(later)
        assert [item["text"] for item in final["items"]] == ["正文 0", "正文 1"]
        assert final["evidenceCompleteness"]["complete"] is True
        assert final["evidenceCompleteness"]["requiresPriorPages"] is False
    assert calls == [first, later]


async def test_pending_page_cannot_claim_complete_evidence():
    class Invalid(Service):
        async def read(self, payload):
            data = await super().read(payload)
            data["evidenceCompleteness"]["complete"] = True
            return data
    response = await build_read_category_evidence_tool(Invalid(), TradeEventBus())(["evidence-1"], "release-1")
    assert response.state == ToolResultState.ERROR


def test_source_manifest_freezes_and_resolves_shared_knowledge_files():
    from scripts.eval.harness.contracts import source_manifest, manifest_source_path, digest
    source = source_manifest()
    shared = {name: value for name, value in source["files"].items() if name.startswith("dependencies/knowledge/")}
    assert shared
    for name, value in shared.items():
        assert manifest_source_path(name).suffix == ".py"
        assert digest(manifest_source_path(name).read_bytes()) == value


async def test_real_sdk_http_search_and_fixed_release_read_use_isolated_service(tmp_path):
    """只创建临时库和合成教学段落，不读取或修改运行知识库。"""
    from threading import Thread
    from knowledge.api import create_server
    from knowledge.auth import AuthRegistry, Principal
    from knowledge.service import KnowledgeService

    public = KnowledgeService(tmp_path / "knowledge.db")
    admin = Principal("test-admin", "admin", frozenset({"buyer-category"}), "tenant-test")
    document = public.save_document({"knowledgeSpace": "buyer-category", "categoryId": "electronics.mobile.power-adapters",
        "title": "隔离教学：充电头", "content": "充电头采购先确认设备型号。这是隔离测试资料。",
        "scope": {"platformCode": "AMAZON", "countryCode": "DE"}, "kind": "PROCEDURE",
        "sourceRefs": [{"sourceId": "test-teaching-record", "sourceKind": "teaching"}]}, admin)
    public.publish_document(document["documentId"], {"expectedRevision": document["revision"], "reviewedBy": "test-only"}, admin)
    server = create_server(public, AuthRegistry(buyer_token="synthetic-buyer-token"), port=0)
    thread = Thread(target=server.serve_forever, daemon=True); thread.start()
    settings = sdk_settings(); settings.knowledge_service_url = f"http://127.0.0.1:{server.server_port}"
    adapter = SharedCategoryKnowledge(settings)
    try:
        with CommerceContext.bind(CommerceContextSnapshot("session", "buyer", "zh-CN", "CNY", workspace_id="tenant-test")):
            found = await build_category_insight_tool(None, TradeEventBus(), service=adapter)("充电头采购", countryCode="DE", platformCode="AMAZON")
            assert found.state == ToolResultState.SUCCESS
            search = result(found)
            assert search["insights"] and search["knowledgeSpace"] == "buyer-category"
            read = await build_read_category_evidence_tool(adapter, TradeEventBus())(
                [search["insights"][0]["evidenceId"]], search["releaseId"])
            assert read.state == ToolResultState.SUCCESS
            assert result(read)["releaseId"] == search["releaseId"]
            assert "隔离测试资料" in result(read)["items"][0]["text"]
            assert result(read)["retrievalContext"] == {"categoryId": None, "platformCode": "AMAZON", "countryCode": "DE"}
            # 同一采购会话可以比较多国，但旧分支必须显式保留原国家，不能被新查询重写。
            await build_category_insight_tool(None, TradeEventBus(), service=adapter)("充电头采购", countryCode="US")
            old_branch = await build_read_category_evidence_tool(adapter, TradeEventBus())(
                [search["insights"][0]["evidenceId"]], search["releaseId"])
            assert result(old_branch)["retrievalContext"]["countryCode"] == "DE"
        with CommerceContext.bind(CommerceContextSnapshot("another-session", "another-buyer", "zh-CN", "CNY", workspace_id="tenant-test")):
            another = await build_category_insight_tool(None, TradeEventBus(), service=adapter)("充电头采购", countryCode="US", platformCode="AMAZON")
            assert result(another)["insights"] == []
            borrowed = await build_read_category_evidence_tool(adapter, TradeEventBus())(
                [search["insights"][0]["evidenceId"]], search["releaseId"])
            assert borrowed.state == ToolResultState.ERROR
            assert result(borrowed)["error"]["code"] == "evidence_not_issued"
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=2); public.close()
