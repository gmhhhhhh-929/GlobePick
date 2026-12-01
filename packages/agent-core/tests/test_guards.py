import pytest
from agent_core.guards import ProgressGuard, GuardViolation


def test_product_can_ignore_volatile_metadata_but_not_revisions():
    guard = ProgressGuard(ignored_fields={'observedAt'})
    for stamp in ['one', 'two']:
        guard.before_tool('read', {'id': 'sku'})
        guard.after_tool('read', {'id': 'sku'}, {'revision': 1, 'observedAt': stamp})
    with pytest.raises(GuardViolation, match='AGENT_LOOP_DETECTED'):
        guard.before_tool('read', {'id': 'sku'})
    independent = ProgressGuard()
    for revision in range(6):
        independent.before_tool('read', {})
        independent.after_tool('read', {}, {'revision': revision})
    assert independent.snapshot()['toolCalls'] == 6


def test_failed_attempts_count_against_same_argument_budget():
    guard = ProgressGuard()
    guard.before_tool('read', {})
    guard.before_tool('read', {})
    with pytest.raises(GuardViolation):
        guard.before_tool('read', {})
