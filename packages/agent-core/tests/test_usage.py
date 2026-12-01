from dataclasses import dataclass

from agent_core.usage import calculate_cost, extract_usage


def test_provider_usage_preserves_unknown_instead_of_zero():
    assert extract_usage(None)['inputTokens'] is None
    assert extract_usage({'usage': {'input_tokens': 12}})['outputTokens'] is None
    usage = extract_usage({'usage': {'prompt_tokens': 20, 'completion_tokens': 3,
                                    'prompt_tokens_details': {'cached_tokens': 5}}})
    assert usage['totalTokens'] == 23
    assert usage['cachedInputTokens'] == 5
    assert extract_usage({'usage': {'prompt_tokens': True}})['inputTokens'] is None


def test_cost_uses_decimal_and_currency_and_requires_complete_usage():
    price = {'inputPerMillion': '2', 'outputPerMillion': '6', 'currency': 'CNY'}
    usage = extract_usage({'usage': {'input_tokens': 1000000, 'output_tokens': 500000}})
    assert calculate_cost(usage, price)['amount'] == '5'
    assert calculate_cost(extract_usage(None), price)['status'] == 'UNKNOWN'


def test_sdk_cache_defaults_cannot_be_claimed_as_provider_reported():
    @dataclass
    class ChatUsage:
        input_tokens: int = 3
        output_tokens: int = 2
        cache_input_tokens: int = 0
        cache_creation_input_tokens: int = 0
    assert extract_usage(type('Response', (), {'usage': ChatUsage()})())['cachedInputTokens'] is None
