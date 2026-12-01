"""供应商真实用量归一化与精确费用计算；不将未知计为零。"""
from dataclasses import asdict, is_dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

def _mapping(value: Any) -> dict:
    if value is None:return {}
    if isinstance(value,dict):return value
    if hasattr(value,'model_dump'):return value.model_dump(mode='json')
    if is_dataclass(value):return asdict(value)
    return dict(vars(value)) if hasattr(value,'__dict__') else {}


def _number(value: Any) -> int | None:
    return value if isinstance(value,int) and not isinstance(value,bool) and value>=0 else None


def extract_usage(response: Any) -> dict:
    raw=response.get('usage') if isinstance(response,dict) else getattr(response,'usage',None)
    data=_mapping(raw)
    input_tokens=_number(data.get('input_tokens',data.get('prompt_tokens')))
    output_tokens=_number(data.get('output_tokens',data.get('completion_tokens')))
    details=_mapping(data.get('input_tokens_details') or data.get('prompt_tokens_details'))
    cached=_number(data.get('cache_input_tokens',details.get('cached_tokens')))
    creation=_number(data.get('cache_creation_input_tokens'))
    # AgentScope ChatUsage 的缓存字段默认0；没有原始字段证据时不能声称供应商报告了0。
    sdk_defaults=is_dataclass(raw) and type(raw).__name__=='ChatUsage'
    if sdk_defaults and cached==0:cached=None
    if sdk_defaults and creation==0:creation=None
    total=_number(data.get('total_tokens'))
    if total is None and input_tokens is not None and output_tokens is not None:total=input_tokens+output_tokens
    status='KNOWN' if input_tokens is not None and output_tokens is not None else 'PARTIAL' if input_tokens is not None or output_tokens is not None else 'UNKNOWN'
    return {'status':status,'inputTokens':input_tokens,'outputTokens':output_tokens,'totalTokens':total,'cachedInputTokens':cached,'cacheCreationInputTokens':creation,'source':'PROVIDER_RESPONSE' if data else 'NOT_RETURNED','notice':'仅记录供应商返回usage，估算输入另列，不用0代替未知；SDK缓存字段默认0无法证明供应商返回时保持未知。'}


def calculate_cost(usage: dict,pricing: dict | None) -> dict:
    unknown={'status':'UNKNOWN','amount':None,'currency':(pricing or {}).get('currency'),'source':'NO_COMPLETE_PRICING_OR_USAGE'}
    if not pricing or usage.get('status')!='KNOWN':return unknown
    try:
        input_rate=Decimal(str(pricing['inputPerMillion']));output_rate=Decimal(str(pricing['outputPerMillion']))
        currency=pricing.get('currency')
        if not currency or not input_rate.is_finite() or not output_rate.is_finite() or input_rate<0 or output_rate<0:return unknown
        if pricing.get('cachedInputPerMillion') is not None and usage.get('cachedInputTokens') is None:return unknown
        amount=(Decimal(usage['inputTokens'])*input_rate+Decimal(usage['outputTokens'])*output_rate)/Decimal(1000000)
        if usage.get('cachedInputTokens') is not None and pricing.get('cachedInputPerMillion') is not None:
            cached_rate=Decimal(str(pricing['cachedInputPerMillion']))
            if not cached_rate.is_finite() or cached_rate<0:return unknown
            cached=usage['cachedInputTokens']
            if cached>usage['inputTokens']:return unknown
            amount+=Decimal(cached)*(cached_rate-input_rate)/Decimal(1000000)
        return {'status':'KNOWN','amount':str(amount.normalize()),'currency':currency,'source':'PROVIDER_USAGE_X_CONFIGURED_RATE','pricing':{key:pricing[key] for key in ['inputPerMillion','outputPerMillion','cachedInputPerMillion','currency','effectiveAt','source'] if key in pricing}}
    except (KeyError,InvalidOperation,ValueError,TypeError):return unknown
