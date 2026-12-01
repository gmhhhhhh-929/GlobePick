from scripts.eval.harness.contracts import source_manifest
from scripts.eval.run_manifest import worktree_fingerprint


def test_harness_and_general_manifest_detect_core_changes(tmp_path):
    core = tmp_path / 'packages/agent-core/src/agent_core'
    core.mkdir(parents=True)
    file = core / 'context.py'
    file.write_text('x=1')
    harness = source_manifest(tmp_path)
    general = worktree_fingerprint(tmp_path)
    file.write_text('x=2')
    assert source_manifest(tmp_path)['sha256'] != harness['sha256']
    assert worktree_fingerprint(tmp_path)['sha256'] != general['sha256']
