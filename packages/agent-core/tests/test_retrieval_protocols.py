"""公共检索协议必须拒绝错位向量与不完整精排分数。"""
import math
import pytest
from agent_core.retrieval import (
    validate_embedding_vectors, validate_rerank_scores,
    rerank_endpoint, rerank_request, embedding_space_key,
)


def test_embedding_vectors_restore_order_and_validate_dimension():
    body = {'data': [{'index': 1, 'embedding': [0.2, 0.3]}, {'index': 0, 'embedding': [0.1, 0.4]}]}
    assert validate_embedding_vectors(body, 2, 2) == [[0.1, 0.4], [0.2, 0.3]]


@pytest.mark.parametrize('data', [
    [{'index': 0, 'embedding': [0., 0.]}],
    [{'index': 0, 'embedding': [math.nan, 0.]}],
    [{'index': 0, 'embedding': [1.]}],
    [{'index': True, 'embedding': [1., 1.]}],
    [{'index': 1, 'embedding': [1., 1.]}],
    [],
])
def test_invalid_embedding_is_never_reused(data):
    with pytest.raises(ValueError):
        validate_embedding_vectors({'data': data}, 1, 2)


def test_rerank_restores_flat_and_dashscope_order():
    rows = [{'index': 1, 'score': -2.}, {'index': 0, 'relevance_score': 3.}]
    assert validate_rerank_scores({'results': rows}, 2) == [3., -2.]
    assert validate_rerank_scores({'output': {'results': rows}}, 2, 'dashscope') == [3., -2.]


@pytest.mark.parametrize('rows', [[], [{'index': 0, 'score': 0.1}], [{'index': 0, 'score': .1}, {'index': 0, 'score': .2}], [{'index': 0, 'score': math.inf}, {'index': 1, 'score': .2}]])
def test_incomplete_rerank_fails_closed(rows):
    with pytest.raises(ValueError):
        validate_rerank_scores({'results': rows}, 2)


def test_rerank_keeps_full_endpoint_and_protocol():
    assert rerank_endpoint('https://host/v1/services/reranker/') == 'https://host/v1/services/reranker'
    assert rerank_endpoint('https://host/v1') == 'https://host/v1/rerank'
    assert rerank_request('rank', 'q', ['a', 'b'], 'dashscope')['parameters']['top_n'] == 2


def test_embedding_key_ignores_credentials_and_preserves_existing_json_contract():
    assert embedding_space_key('https://u:secret@host/v1?key=abc', 'model', 384, 'v1') == embedding_space_key('https://host/v1', 'model', 384, 'v1')
    assert embedding_space_key('https://host/v1','model',384,'v1') != embedding_space_key('https://host/v1','model',384,'v2')


def test_explicit_embedding_model_and_version_must_match_even_with_same_dimension():
    from agent_core.retrieval import validate_embedding_identity
    with pytest.raises(ValueError,match='模型'):
        validate_embedding_identity({'model':'wrong','model_version':'v1'},'embed','v1')
    with pytest.raises(ValueError,match='版本'):
        validate_embedding_identity({'model':'embed','model_version':'v2'},'embed','v1')
    observed=validate_embedding_identity({'model':'embed','model_version':'v1'},'embed','v1')
    assert observed['modelObserved'] is True and observed['versionObserved'] is True
    unknown=validate_embedding_identity({'data':[]},'embed','v1')
    assert unknown['modelObserved'] is False and unknown['versionObserved'] is False


@pytest.mark.asyncio
async def test_http_embedding_rejects_same_dimension_changed_weights_and_retains_usage(monkeypatch):
    import httpx
    from agent_core.retrieval import EmbeddingHTTPClient
    real=httpx.AsyncClient
    def factory(**kwargs):
        kwargs['transport']=httpx.MockTransport(lambda req:httpx.Response(200,json={
            'model':'embed','model_version':'v2','usage':{'prompt_tokens':11},
            'data':[{'index':0,'embedding':[.1,.2]}]}))
        return real(**kwargs)
    monkeypatch.setattr(httpx,'AsyncClient',factory)
    samples=[]
    client=EmbeddingHTTPClient('http://localhost/v1','','embed',dimension=2,version='v1',usage_sink=samples.append)
    with pytest.raises(RuntimeError):await client.embed('背包')
    assert len(samples)==1 and samples[0]['succeeded'] is False and samples[0]['input_tokens']==11


@pytest.mark.asyncio
@pytest.mark.parametrize('valid_json',[True,False])
async def test_embedding_http_failure_keeps_reported_usage_and_original_status(monkeypatch,valid_json):
    import httpx
    from agent_core.retrieval import EmbeddingHTTPClient
    real=httpx.AsyncClient
    def handler(request):
        if valid_json:return httpx.Response(503,json={'usage':{'prompt_tokens':13},'error':'private upstream data'})
        return httpx.Response(503,text='private invalid upstream body')
    def factory(**kwargs):
        kwargs['transport']=httpx.MockTransport(handler)
        return real(**kwargs)
    monkeypatch.setattr(httpx,'AsyncClient',factory)
    samples=[]
    client=EmbeddingHTTPClient('http://localhost/v1','','embed',usage_sink=samples.append)
    with pytest.raises(httpx.HTTPStatusError) as failure:await client.embed('背包')
    assert failure.value.response.status_code==503
    assert samples[0]['input_tokens']==(13 if valid_json else None)
    assert samples[0]['succeeded'] is False
    assert 'private' not in str(samples)
