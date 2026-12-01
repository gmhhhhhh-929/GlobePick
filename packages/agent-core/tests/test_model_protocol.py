import pytest
from agent_core.model_protocol import ModelProtocolViolation, ResponseContract


def test_no_tool_and_undeclared_tool_are_rejected_before_execution():
    seen = []
    contract = ResponseContract({'tool_choice': 'none'}, lambda **event: seen.append(event))
    with pytest.raises(ModelProtocolViolation):
        contract.validate(['write_order'])
    assert seen[-1]['protocol_status'] == 'tools_forbidden'


def test_required_policy_is_injected_by_product_without_business_names_in_core():
    request = {'tools': [{'type': 'function', 'function': {'name': 'read_catalog'}}],
               'tool_choice': {'type': 'function', 'function': {'name': 'read_catalog'}}}
    contract = ResponseContract(request, lambda **event: None, strict_required=lambda name: True)
    with pytest.raises(ModelProtocolViolation):
        contract.validate([])
