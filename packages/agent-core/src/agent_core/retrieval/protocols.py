"""Embedding / 专用重排协议；与产品领域和存储无关。"""
from __future__ import annotations

import hashlib
import json
import math
from urllib.parse import urlsplit, urlunsplit


def embedding_space_key(endpoint: str, model: str, dimension: int, version: str = '') -> str:
    """沿用 Globex 的身份编码；认证信息不能进入向量身份或日志。"""
    url = urlsplit(endpoint.rstrip('/'))
    host = url.hostname or ''
    if ':' in host:
        host = f'[{host}]'
    clean = urlunsplit((url.scheme, host + (f':{url.port}' if url.port else ''), url.path, '', ''))
    identity = {'endpoint': clean, 'model': model, 'version': version,
                'configured_dimension': dimension}
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def validate_embedding_identity(body, model: str, version: str = '') -> dict:
    """只核对供应商显式返回的身份；缺失 metadata 不冒充已观测。"""
    if not isinstance(body, dict):
        raise ValueError('embedding 响应异常：必须为对象')
    model_observed, version_observed = 'model' in body, 'model_version' in body
    if model_observed and body['model'] != model:
        raise ValueError('embedding 响应模型与固定请求模型不一致')
    if version_observed and body['model_version'] != version:
        raise ValueError('embedding 响应权重版本与配置向量空间不一致')
    return {'modelObserved': model_observed, 'versionObserved': version_observed,
            'responseModel': body.get('model') if model_observed else None,
            'responseVersion': body.get('model_version') if version_observed else None}


def validate_embedding_vectors(body, count: int, expected_dimension: int | None = None,
                               *, reject_zero: bool = True) -> list[list[float]]:
    rows = body.get('data') if isinstance(body, dict) else None
    if not isinstance(rows, list) or len(rows) != count:
        raise ValueError('embedding 响应异常：data 数量不匹配')
    ordered: list[list[float] | None] = [None] * count
    dimension = expected_dimension
    for item in rows:
        index = item.get('index') if isinstance(item, dict) else None
        if type(index) is not int or not 0 <= index < count or ordered[index] is not None:
            raise ValueError('embedding 响应异常：候选索引不合法或重复')
        vector = item.get('embedding')
        if not isinstance(vector, list) or not vector:
            raise ValueError('embedding 响应异常：向量不能为空')
        if dimension is None:
            dimension = len(vector)
        if len(vector) != dimension or any(type(v) not in (int, float) or not math.isfinite(v) for v in vector):
            raise ValueError('embedding 响应异常：向量维度或数值无效')
        if reject_zero and not any(v != 0 for v in vector):
            raise ValueError('embedding 响应异常：不接受零向量')
        ordered[index] = [float(v) for v in vector]
    return ordered  # type: ignore[return-value]


def validate_scores(results, count: int) -> list[float]:
    if not isinstance(results, list) or len(results) != count:
        raise ValueError('精排结果数量不匹配')
    scores, seen = [0.0] * count, set()
    for item in results:
        index = item.get('index') if isinstance(item, dict) else None
        if type(index) is not int or not 0 <= index < count or index in seen:
            raise ValueError('精排候选索引不合法或重复')
        score = item.get('relevance_score', item.get('score'))
        if type(score) not in (int, float) or not math.isfinite(score):
            raise ValueError('精排分数必须为有限数值')
        scores[index] = float(score)
        seen.add(index)
    return scores


def validate_rerank_scores(body, count: int, protocol: str = 'flat') -> list[float]:
    if protocol not in ('flat', 'dashscope'):
        raise ValueError('RERANKER_PROTOCOL 只支持 flat / dashscope')
    if not isinstance(body, dict) or body.get('success') is False or body.get('code') or body.get('error'):
        raise ValueError('reranker 业务错误或响应无效')
    container = body.get('output', {}) if protocol == 'dashscope' else body
    return validate_scores(container.get('results') if isinstance(container, dict) else None, count)


def rerank_endpoint(base_url: str) -> str:
    endpoint = base_url.rstrip('/')
    return endpoint if endpoint.endswith(('/rerank', '/reranker', '/reranks', '/text-rerank')) else f'{endpoint}/rerank'


def rerank_request(model: str, query: str, documents: list[str], protocol: str = 'flat') -> dict:
    inputs = {'query': query, 'documents': documents}
    if protocol == 'flat':
        return {'model': model, **inputs, 'top_n': len(documents)}
    if protocol == 'dashscope':
        return {'model': model, 'input': inputs,
                'parameters': {'top_n': len(documents), 'return_documents': False}}
    raise ValueError('RERANKER_PROTOCOL 只支持 flat / dashscope')
