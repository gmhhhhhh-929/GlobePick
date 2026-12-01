"""专用 reranker HTTP 客户端；失败显式降级，不调用聊天模型。"""

from __future__ import annotations

import math
import time
import httpx
from app.domain.catalog.ports.retrieval_ports import Reranker
from app.infrastructure.settings import Settings
from app.infrastructure.context_usage import context_call_kind, record_context_usage
from agent_core.retrieval import rerank_endpoint, rerank_request, validate_scores


class RerankerServiceError(RuntimeError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


class HttpReranker(Reranker):
    def __init__(self, settings: Settings, timeout_seconds: float | None = None):
        self._url = rerank_endpoint(settings.reranker_base_url)
        self._api_key = settings.reranker_api_key or settings.llm_api_key
        self._model = settings.reranker_model
        self._protocol = settings.reranker_protocol
        self._timeout = (
            timeout_seconds
            if timeout_seconds is not None
            else settings.reranker_timeout_seconds
        )
        if self._protocol not in ("flat", "dashscope"):
            raise ValueError("RERANKER_PROTOCOL 只支持 flat / dashscope")
        if not math.isfinite(self._timeout) or self._timeout <= 0:
            raise ValueError("reranker 超时须为正有限数")

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        if not documents:
            return []
        # 只复用完全相同文本的相关性分数，不合并商品/SKU/报价或返回位置。
        unique_documents = list(dict.fromkeys(documents))
        # 公共协议要求全部候选，缺项不能补零。
        body = rerank_request(self._model, query, unique_documents, self._protocol)
        started, usage = time.monotonic(), {}
        token = context_call_kind.set("rerank")
        try:
            # 不跟随重定向，防止认证头转发至未知主机。
            async with httpx.AsyncClient(
                timeout=self._timeout, follow_redirects=False
            ) as client:
                response = await client.post(
                    self._url,
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json=body,
                )
                try:
                    result = response.json()
                except ValueError as error:
                    # 非 JSON 的失败响应仍保留 HTTP 状态，避免协议错误掩盖原故障。
                    response.raise_for_status()
                    raise RerankerServiceError(
                        "invalid_json",
                        "reranker 返回空响应或无效 JSON；请核对服务地址和协议",
                    ) from error
                usage = result.get("usage") or {} if isinstance(result, dict) else {}
                response.raise_for_status()
            if not isinstance(result, dict):
                raise RerankerServiceError(
                    "invalid_response", "reranker 响应必须是对象"
                )
            if (
                result.get("success") is False
                or result.get("code")
                or result.get("error")
            ):
                # 不将服务原文（可能含请求数据）写入日志。
                missing = "未找到模型" in str(result.get("message", ""))
                raise RerankerServiceError(
                    "model_unavailable" if missing else "service_error",
                    "reranker 模型未注册或无访问权限；请核对网关开通的模型与独立密钥"
                    if missing
                    else "reranker 业务错误；请核对服务协议和配置",
                )
            container = (
                result.get("output", {}) if self._protocol == "dashscope" else result
            )
            scores = validate_scores(container.get("results"), len(unique_documents))
            by_text = dict(zip(unique_documents, scores))
            return [by_text[document] for document in documents]
        finally:
            input_tokens = (
                usage.get("input_tokens", usage.get("prompt_tokens"))
                if isinstance(usage, dict)
                else None
            )
            if type(input_tokens) is not int or input_tokens < 0:
                input_tokens = None
            record_context_usage(
                input_tokens, None, (time.monotonic() - started) * 1000
            )
            context_call_kind.reset(token)


