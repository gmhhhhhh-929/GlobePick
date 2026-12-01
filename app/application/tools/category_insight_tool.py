# -*- coding: utf-8 -*-
"""category_insight_tool

品类洞察工具（RAG）：回答"这个品类当前热卖什么、看哪些属性、价格区间、有什么坑"
这类选购常识问题，与 product_search_tool（出具体商品清单）分工明确。

注意：本模块不能用 `from __future__ import annotations`（AgentScope schema 生成依赖运行时注解）。
"""
import json
from pathlib import Path

from agentscope.message import TextBlock, ToolResultState
from agentscope.rag import KnowledgeBase
from agentscope.tool import ToolChunk

from app.infrastructure.context import CommerceContext
from app.infrastructure.eventbus import TradeEventBus
from app.infrastructure.rag.category_knowledge import (
    has_answerable_knowledge,
    keyword_fallback_insights,
    policy_fact_status,
)


def _chunk_text(content) -> str:
    """Chunk.content 是 TextBlock / DataBlock 而非纯字符串，统一归一为可序列化文本。"""
    if isinstance(content, str):
        return content
    text = getattr(content, "text", None)
    if text is not None:
        return text
    if isinstance(content, dict):
        return content.get("text") or str(content)
    return str(content)


def _build_fixture_category_insight_tool(
    knowledge_base: KnowledgeBase,
    bus: TradeEventBus,
    fallback_knowledge_dir: Path | None = None,
):
    async def category_insight_tool(question: str, top_k: int = 3) -> ToolChunk:
        """查询品类洞察知识库：热卖款型、关键属性判断口径、价格区间、避坑点、跨境通则。

        适用于"这个品类怎么挑""现在流行什么""多少钱算合理""有什么坑"这类选购常识问题；
        需要具体商品清单与价格时用 product_search_tool。

        Args:
            question (`str`):
                自然语言问题，建议带上品类词，如"旅行装备怎么挑材质"、"美国免税额度多少"。
            top_k (`int`):
                返回知识片段数量，默认 3。
        """
        session_id = CommerceContext.current_session_id()
        bus.publish(
            session_id,
            "tool.invoke",
            {"tool": "category_insight_tool", "args": {"question": question, "top_k": top_k}},
        )
        try:
            from app.infrastructure.rag.knowledge_retrieval import search_knowledge
            results = await search_knowledge(knowledge_base, question, top_k)
        except Exception as err:  # noqa: BLE001 —— 知识库不可用时如实降级，不编造洞察
            fallback = (
                keyword_fallback_insights(question, fallback_knowledge_dir, top_k)
                if fallback_knowledge_dir is not None
                else []
            )
            if fallback:
                for insight in fallback:
                    insight["policy_fact_status"] = policy_fact_status(insight["metadata"])
                bus.publish(session_id, "tool.result", {
                    "tool": "category_insight_tool",
                    "hit_count": len(fallback),
                    "abstained": False,
                    "retrieval_mode": "keyword_fallback",
                    "degraded_reason": str(err),
                    "policy_fact_statuses": [insight["policy_fact_status"] for insight in fallback],
                })
                return ToolChunk(
                    content=[TextBlock(type="text", text=json.dumps({
                        "insights": fallback,
                        "retrieval_mode": "keyword_fallback",
                    }, ensure_ascii=False))],
                    state=ToolResultState.SUCCESS,
                )
            bus.publish(session_id, "tool.result", {"tool": "category_insight_tool", "error": str(err)})
            return ToolChunk(
                content=[TextBlock(type="text", text=f"[error] 品类知识库不可用：{err}")],
                state=ToolResultState.ERROR,
            )

        if not has_answerable_knowledge(results):
            reason = "当前知识库没有足够相关且可验证的资料，不能据此作确定性回答"
            bus.publish(
                session_id,
                "tool.result",
                {"tool": "category_insight_tool", "hit_count": 0, "abstained": True, "reason": reason},
            )
            return ToolChunk(
                content=[TextBlock(type="text", text=json.dumps({"insights": [], "unanswerable": True, "reason": reason}, ensure_ascii=False))],
                state=ToolResultState.SUCCESS,
            )

        insights = []
        for item in results:
            metadata = {
                key: item.chunk.metadata[key]
                for key in ("source_reference", "source_type", "published_at", "effective_from", "effective_to", "region", "version", "topic")
                if item.chunk.metadata and key in item.chunk.metadata
            }
            insights.append({
                "content": _chunk_text(item.chunk.content),
                "source": item.chunk.metadata.get("source", item.document_id)
                if item.chunk.metadata
                else item.document_id,
                "score": round(item.score, 4),
                "metadata": metadata,
                "policy_fact_status": policy_fact_status(metadata),
            })
        bus.publish(
            session_id,
            "tool.result",
            {
                "tool": "category_insight_tool", "hit_count": len(insights), "abstained": False,
                "policy_fact_statuses": [insight["policy_fact_status"] for insight in insights],
            },
        )
        return ToolChunk(
            content=[TextBlock(type="text", text=json.dumps({"insights": insights}, ensure_ascii=False))],
            state=ToolResultState.SUCCESS,
        )

    return category_insight_tool


def build_category_insight_tool(
    knowledge_base,
    bus: TradeEventBus,
    fallback_knowledge_dir: Path | None = None,
    *,
    service=None,
    mode: str = "shared",
):
    """正式默认走公共服务；本地合成资料必须显式开启 fixture 模式。"""
    if mode not in {"shared", "fixture"}:
        raise ValueError("品类知识模式只支持 shared 或 fixture")
    fixture = _build_fixture_category_insight_tool(knowledge_base, bus, fallback_knowledge_dir) if mode == "fixture" else None

    async def category_insight_tool(
        question: str,
        top_k: int = 3,
        categoryId: str | None = None,
        platformCode: str | None = None,
        countryCode: str | None = None,
    ) -> ToolChunk:
        """按需查询买家品类知识；命中后用 read_category_evidence 固定版本回读。

        Args:
            question: 买家的品类问题。知识不能证明具体供应商符合要求。
            top_k: 返回段落数量，1 至 10，默认 3。
            categoryId: 已确认的规范品类 ID；未知可省略，不编造。
            platformCode: 已确认的真实平台代码；未知可省略，Globex 不是平台。
            countryCode: 用户指定的目标国家代码；已明确不重复问，未知不默认为全球。
        """
        if fixture is not None:
            response = await fixture(question=question, top_k=top_k)
            if response.state == ToolResultState.SUCCESS:
                data = json.loads(response.content[0].text)
                data.update({"knowledgeMode": "fixture", "formalKnowledge": False,
                             "unanswerable": True, "reason": "合成演示资料，仅用于评测，不能作为采购事实或正式政策依据"})
                response.content[0].text = json.dumps(data, ensure_ascii=False)
            return response
        session_id = CommerceContext.current_session_id()
        payload = {"query": question, "topK": top_k,
                   **{key: value for key, value in {"categoryId": categoryId, "platformCode": platformCode,
                                                   "countryCode": countryCode}.items() if value is not None}}
        bus.publish(session_id, "tool.invoke", {"tool": "category_insight_tool", "args": payload})
        try:
            if not isinstance(question, str) or not question.strip() or not 1 <= len(question) <= 4000:
                raise ValueError("问题需为 1 至 4000 字符")
            if type(top_k) is not int or not 1 <= top_k <= 10:
                raise ValueError("段落数量需为 1 至 10")
            if service is None:
                from app.infrastructure.rag.shared_category import CategoryKnowledgeUnavailable
                raise CategoryKnowledgeUnavailable("not_configured", "公共品类知识服务尚未配置")
            result = await service.search(payload)
            items = result["items"]
            if result.get("knowledgeSpace") != "buyer-category" or not isinstance(items, list) or not isinstance(result.get("releaseId"), str):
                raise ValueError("公共知识响应缺少有效段落或固定发布版本")
            data = {**result, "insights": items, "knowledgeMode": "shared",
                    "unanswerable": not items, "requiresEvidenceRead": bool(items)}
            bus.publish(session_id, "tool.result", {"tool": "category_insight_tool", "hit_count": len(items),
                        "abstained": not items, "releaseId": result["releaseId"]})
            return ToolChunk(content=[TextBlock(type="text", text=json.dumps(data, ensure_ascii=False))], state=ToolResultState.SUCCESS)
        except Exception as error:
            return _knowledge_error(bus, session_id, "category_insight_tool", error, "insights")

    return category_insight_tool


def _knowledge_error(bus, session_id, tool, error, result_key):
    from app.infrastructure.rag.shared_category import CategoryKnowledgeUnavailable
    code = error.code if isinstance(error, CategoryKnowledgeUnavailable) else "invalid_request_or_service_error"
    message = str(error) if isinstance(error, CategoryKnowledgeUnavailable) else "公共品类知识请求或响应无效，未使用演示资料替代"
    bus.publish(session_id, "tool.result", {"tool": tool, "error": code, "abstained": True})
    return ToolChunk(content=[TextBlock(type="text", text=json.dumps({result_key: [], "unanswerable": True,
        "error": {"code": code, "message": message}}, ensure_ascii=False))], state=ToolResultState.ERROR)


def build_read_category_evidence_tool(service, bus: TradeEventBus):
    async def read_category_evidence(
        evidenceIds: list[str], releaseId: str, continuation: str | None = None,
    ) -> ToolChunk:
        """读取本会话检索引用的固定版本正文；retrievalContext 说明原检索条件，不能当成新国家条件。

        未完整读取不能作确定结论；恢复会话或拿到其他会话的句柄时须先按当前需求重新检索。

        Args:
            evidenceIds: 本会话 category_insight_tool 返回的证据 ID，不能编造，1 至 20 个。
            releaseId: 同次检索返回的 releaseId，不能改用其它版本。
            continuation: 上一页返回的 nextContinuation；有续页时继续读取。
        """
        session_id = CommerceContext.current_session_id()
        bus.publish(session_id, "tool.invoke", {"tool": "read_category_evidence",
                    "args": {"evidenceIds": evidenceIds, "releaseId": releaseId}})
        try:
            if not isinstance(evidenceIds, list) or not 1 <= len(evidenceIds) <= 20 or any(not isinstance(x, str) or not x.strip() for x in evidenceIds):
                raise ValueError("需提供 1 至 20 个检索返回的证据 ID")
            if not isinstance(releaseId, str) or not releaseId.strip():
                raise ValueError("需提供检索返回的发布版本")
            if service is None:
                from app.infrastructure.rag.shared_category import CategoryKnowledgeUnavailable
                raise CategoryKnowledgeUnavailable("not_configured", "公共品类知识服务尚未配置")
            result = await service.read({"evidenceIds": evidenceIds, "releaseId": releaseId,
                                         **({"continuation": continuation} if continuation is not None else {})})
            if result.get("knowledgeSpace") != "buyer-category" or result.get("releaseId") != releaseId or not isinstance(result.get("items"), list):
                raise ValueError("知识证据版本不一致，不能使用本次正文")
            completeness = result.get("evidenceCompleteness")
            if not isinstance(completeness, dict) or type(completeness.get("complete")) is not bool:
                raise ValueError("知识证据缺少完整性状态")
            if result.get("nextContinuation") and completeness["complete"]:
                raise ValueError("知识证据仍有续页，不能标记完整")
            bus.publish(session_id, "tool.result", {"tool": "read_category_evidence", "hit_count": len(result["items"]),
                        "releaseId": releaseId, "evidenceCompleteness": result.get("evidenceCompleteness")})
            return ToolChunk(content=[TextBlock(type="text", text=json.dumps(result, ensure_ascii=False))], state=ToolResultState.SUCCESS)
        except Exception as error:
            return _knowledge_error(bus, session_id, "read_category_evidence", error, "items")

    return read_category_evidence
