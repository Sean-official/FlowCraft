from pathlib import Path
import time

import pytest

from flowcraft.execution.file_policy import ApprovalRequired, Conflict, Denied, FilePolicy, ReplayBlocked, Unsupported, fingerprint
from flowcraft.execution.file_publication import ApiCopyBackend, GuardedCopyExecutor
from flowcraft.execution.action_ledger import Ledger


@pytest.fixture
def setup(tmp_path):
    root = tmp_path / 'workspace'
    root.mkdir()
    source = root / 'source.txt'
    source.write_text('prepared input', encoding='utf-8')
    policy = FilePolicy(root)
    ledger = Ledger(tmp_path / 'actions.sqlite3')
    return root, source, policy, ledger


def test_copy_verified_and_repeated_request_does_not_write(setup):
    root, source, policy, ledger = setup
    p = policy.prepare('r', 'a', source, root / 'new.txt')
    executor = GuardedCopyExecutor(policy, ledger)
    first = executor.execute(p)
    modified = (root / 'new.txt').stat().st_mtime_ns
    assert executor.execute(p) == first
    assert (root / 'new.txt').stat().st_mtime_ns == modified
    assert ledger.state(p)['state'] == 'VERIFIED'


@pytest.mark.parametrize('target', ['../outside.txt', '../../escape.txt'])
def test_escape_is_denied_before_creating_file(setup, target):
    _, source, policy, _ = setup
    with pytest.raises(Denied):
        policy.prepare('r', 'a', source, target)


def test_symlink_escape_is_denied(setup, tmp_path):
    root, source, policy, _ = setup
    outside = tmp_path / 'outside'
    outside.mkdir()
    try:
        (root / 'link').symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip('Creating Windows symlinks is not permitted in this session')
    with pytest.raises(Denied):
        policy.prepare('r', 'a', source, root / 'link' / 'escaped.txt')


def test_unapproved_and_rejected_overwrites_preserve_original(setup):
    root, source, policy, ledger = setup
    target = root / 'existing.txt'
    target.write_text('original')
    p = policy.prepare('r', 'a', source, target)
    executor = GuardedCopyExecutor(policy, ledger)
    with pytest.raises(ApprovalRequired):
        executor.execute(p)
    rejected = ledger.decide(p, False, actor='test-operator')
    with pytest.raises(Denied):
        executor.execute(p, approval_id=rejected)
    assert target.read_text() == 'original'
    approved = ledger.decide(p, True, actor='test-operator')
    executor.execute(p, approval_id=approved)
    assert fingerprint(target) == p.source_hash


def test_expired_or_wrong_action_approval_cannot_write(setup):
    root, source, policy, ledger = setup
    target = root / 'existing.txt'
    target.write_text('original')
    p = policy.prepare('r', 'a', source, target)
    expired = ledger.decide(p, True, actor='test', ttl_s=-1)
    with pytest.raises(Denied):
        GuardedCopyExecutor(policy, ledger).execute(p, approval_id=expired)
    other = policy.prepare('r', 'other', source, target)
    wrong = ledger.decide(other, True, actor='test')
    with pytest.raises(Denied):
        GuardedCopyExecutor(policy, ledger).execute(p, approval_id=wrong)
    assert target.read_text() == 'original'


def test_changed_target_invalidates_prepared_approval(setup):
    root, source, policy, ledger = setup
    target = root / 'existing.txt'
    target.write_text('original')
    p = policy.prepare('r', 'a', source, target)
    approval = ledger.decide(p, True, actor='test')
    target.write_text('user changed it')
    with pytest.raises(Conflict):
        GuardedCopyExecutor(policy, ledger).execute(p, approval_id=approval)
    assert target.read_text() == 'user changed it'


def test_write_intent_is_durable_before_backend_executes(setup):
    root, source, policy, ledger = setup
    p = policy.prepare('r', 'a', source, root / 'new.txt')
    class InspectBackend(ApiCopyBackend):
        def stage_copy(self, source, staged, timeout_s):
            reopened = Ledger(ledger.path)
            assert reopened.state(p)['state'] == 'IN_FLIGHT'
            return super().stage_copy(source, staged, timeout_s)
    GuardedCopyExecutor(policy, ledger, backend=InspectBackend()).execute(p)


def test_unknown_effect_is_not_replayed_after_restart(setup):
    root, source, policy, ledger = setup
    p = policy.prepare('r', 'a', source, root / 'new.txt')
    ledger.claim(p, 'api', None)
    reopened = Ledger(ledger.path)
    with pytest.raises(ReplayBlocked):
        GuardedCopyExecutor(policy, reopened).execute(p)
    assert not (root / 'new.txt').exists()


def test_timeout_never_publishes_and_never_falls_back(setup):
    root, source, policy, ledger = setup
    p = policy.prepare('r', 'a', source, root / 'new.txt')
    class Slow(ApiCopyBackend):
        def stage_copy(self, source, staged, timeout_s):
            result = super().stage_copy(source, staged, timeout_s)
            time.sleep(0.02)
            return result
    class Never(ApiCopyBackend):
        name = 'gui-test'
        def stage_copy(self, *args):
            raise AssertionError('Unsafe fallback after execution')
    with pytest.raises(TimeoutError):
        GuardedCopyExecutor(policy, ledger, backend=Slow()).execute(p, timeout_s=0.001)
    assert not (root / 'new.txt').exists()
    assert ledger.state(p)['state'] == 'UNKNOWN'




def test_unknown_capability_and_logical_id_parameter_change_are_rejected(setup):
    root, source, policy, ledger = setup
    p = policy.prepare('r', 'a', source, root / 'new.txt')
    with pytest.raises(Denied):
        GuardedCopyExecutor(policy, ledger).execute(p.model_copy(update={'capability': 'shell'}))
    ledger.prepare(p)
    changed = policy.prepare('r', 'a', source, root / 'different.txt')
    with pytest.raises(Conflict):
        GuardedCopyExecutor(policy, ledger).execute(changed)


def test_crash_after_publication_before_result_record_is_not_replayed(setup, monkeypatch):
    root, source, policy, ledger = setup
    p = policy.prepare('r', 'a', source, root / 'new.txt')
    finish = ledger.finish
    def crash_on_success(proposal, state, result):
        if state == 'VERIFIED':
            raise OSError('injected crash before result commit')
        return finish(proposal, state, result)
    monkeypatch.setattr(ledger, 'finish', crash_on_success)
    with pytest.raises(OSError):
        GuardedCopyExecutor(policy, ledger).execute(p)
    assert fingerprint(root / 'new.txt') == p.source_hash
    reopened = Ledger(ledger.path)
    assert reopened.state(p)['state'] == 'UNKNOWN'
    with pytest.raises(ReplayBlocked):
        GuardedCopyExecutor(policy, reopened).execute(p)
