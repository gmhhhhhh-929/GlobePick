"""买家知识服务适配器：身份来自宿主，模型只提供查询条件和证据引用。"""
from __future__ import annotations

from collections import OrderedDict

from app.infrastructure.context import CommerceContext


class CategoryKnowledgeUnavailable(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class SharedCategoryKnowledge:
    def __init__(self, settings, *, client_factory=None):
        self.settings = settings
        self._client_factory = client_factory
        self._continuations = OrderedDict()
        self._issued_evidence = OrderedDict()

    @staticmethod
    def _session_key():
        snapshot = CommerceContext.current()
        scope = getattr(snapshot, "scope", None)
        if scope is None or scope.app_id != "globex" or scope.principal_type != "buyer":
            raise CategoryKnowledgeUnavailable("identity_required", "需要有效的买家会话才能查询品类知识")
        return scope.workspace_id, scope.principal_id, scope.session_id

    async def _call(self, method: str, payload: dict) -> dict:
        snapshot = CommerceContext.current()
        scope = getattr(snapshot, "scope", None)
        if scope is None or scope.app_id != "globex" or scope.principal_type != "buyer":
            raise CategoryKnowledgeUnavailable("identity_required", "需要有效的买家会话才能查询品类知识")
        if not self.settings.knowledge_service_url or not self.settings.knowledge_buyer_token:
            raise CategoryKnowledgeUnavailable("not_configured", "公共品类知识服务尚未配置")
        # 买家空间由服务端 bearer 绑定；模型无法覆盖空间、租户或请求头。
        from knowledge.sdk import AsyncKnowledgeClient, KnowledgeClientError

        factory = self._client_factory or AsyncKnowledgeClient
        client = factory(
            base_url=self.settings.knowledge_service_url,
            token=self.settings.knowledge_buyer_token,
            tenant_id=scope.workspace_id,
            timeout=self.settings.knowledge_timeout_seconds,
        )
        try:
            return await getattr(client, method)(payload)
        except KnowledgeClientError as error:
            # 上游错误正文可能含地址或认证细节，只返回受控说明和错误代码。
            code = error.code if isinstance(error.code, str) and error.code.replace("_", "").isalnum() else "service_error"
            raise CategoryKnowledgeUnavailable(code, "公共品类知识服务无法完成本次请求，请稍后重试或核对知识发布状态") from None
        finally:
            await client.aclose()

    async def search(self, payload: dict) -> dict:
        session = self._session_key()
        result = await self._call("search", payload)
        items, release = result.get("items"), result.get("releaseId")
        if result.get("knowledgeSpace") != "buyer-category" or not isinstance(items, list) or not isinstance(release, str):
            raise CategoryKnowledgeUnavailable("evidence_response_invalid", "公共知识检索响应无效")
        context = {field: payload.get(field) for field in ("categoryId", "platformCode", "countryCode")}
        for item in items:
            evidence_id = item.get("evidenceId")
            if not isinstance(evidence_id, str) or not evidence_id:
                raise CategoryKnowledgeUnavailable("evidence_response_invalid", "公共知识检索缺少证据标识")
            key = (*session, release, evidence_id)
            self._issued_evidence[key] = context
            self._issued_evidence.move_to_end(key)
        while len(self._issued_evidence) > 4096:
            self._issued_evidence.popitem(last=False)
        return {**result, "retrievalContext": context}

    async def read(self, payload: dict) -> dict:
        session = self._session_key()
        release, evidence_ids = payload.get("releaseId"), payload.get("evidenceIds", [])
        contexts = [self._issued_evidence.get((*session, release, evidence_id)) for evidence_id in evidence_ids]
        if not contexts or any(context is None for context in contexts):
            raise CategoryKnowledgeUnavailable("evidence_not_issued", "请先在本会话按当前采购条件重新检索，再读取返回的证据")
        context = contexts[0]
        if any(item != context for item in contexts):
            raise CategoryKnowledgeUnavailable("evidence_context_mismatch", "不能混用不同品类、平台或国家查询的依据")
        key = (*session, release, tuple(evidence_ids))
        continuation = payload.get("continuation")
        previous = self._continuations.get(key) if continuation is not None else None
        if continuation is not None and (previous is None or previous["continuation"] != continuation):
            raise CategoryKnowledgeUnavailable("continuation_chain_invalid", "缺少本会话的前一页依据，请从首段重新读取")
        result = await self._call("read", payload)
        if result.get("knowledgeSpace") != "buyer-category" or result.get("releaseId") != payload.get("releaseId"):
            raise CategoryKnowledgeUnavailable("evidence_version_invalid", "知识依据版本或空间不一致，请重新检索")
        page, items = result.get("page", {}), result.get("items")
        offset, end, total = (page.get(field) for field in ("offset", "end", "total"))
        if (not all(type(value) is int for value in (offset, end, total)) or
                not 0 <= offset < end <= total <= 1000 or not isinstance(items, list) or len(items) != end - offset):
            raise CategoryKnowledgeUnavailable("evidence_page_invalid", "知识依据分页无效，请重新读取")
        if offset != (previous["end"] if previous else 0) or (previous and total != previous["total"]):
            raise CategoryKnowledgeUnavailable("continuation_chain_invalid", "知识依据页面不连续，请从首段重新读取")
        completeness = result.get("evidenceCompleteness", {})
        missing = completeness.get("missingDependencies")
        if not isinstance(missing, list):
            raise CategoryKnowledgeUnavailable("evidence_page_invalid", "知识依据缺少完整性信息")
        accumulated = [*(previous["items"] if previous else []), *items]
        missing = [*(previous["missing"] if previous else []), *missing]
        next_page = result.get("nextContinuation")
        if bool(next_page) != (end < total):
            raise CategoryKnowledgeUnavailable("evidence_page_invalid", "知识依据续页状态不一致")
        if next_page:
            self._continuations[key] = {"continuation": next_page, "end": end, "total": total,
                                        "items": accumulated, "missing": missing}
            self._continuations.move_to_end(key)
            while len(self._continuations) > 256:
                self._continuations.popitem(last=False)
        else:
            self._continuations.pop(key, None)
            # 服务单个末页不声称完整；宿主验证连续页面后回送全部已读正文。
            complete = not missing and len(accumulated) == total
            result = {**result, "items": [{**item, "contextComplete": complete} for item in accumulated],
                      "evidenceCompleteness": {**completeness, "complete": complete,
                          "requiresPriorPages": False, "assembledFromPages": previous is not None,
                          "missingDependencies": missing,
                          "coveredParagraphIds": [item["paragraphId"] for item in accumulated]}}
        return {**result, "retrievalContext": context}
