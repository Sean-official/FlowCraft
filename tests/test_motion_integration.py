"""Synthetic samples and a fake listener exercise the acceptance reporting path."""

import sys
from types import SimpleNamespace

import pytest

from flowcraft.computer import input_observation
from flowcraft.computer.input_observation import InputIsolationMonitor, InputSnapshot
from scripts import accept_native


@pytest.mark.parametrize('changes,matched,phrase', [
    (0, False, '未观察到指针移动'),
    (4, True, '4 次与鼠标设备的相对移动信号同时出现'),
    (3, False, '3 次来源不明'),
])
def test_observe_pointer_does_not_launch_or_save(monkeypatch, changes, matched, phrase):
    class Reading:
        def __init__(self, *, correlate_pointer_motion):
            assert correlate_pointer_motion
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.closed = True
        def report(self):
            assert self.closed
            return {'sample_errors':0, 'observed_change_counts':{'cursor':changes},
                    'pointer_motion':{'status':'available','release_confirmed':True,
                                      'device_correlated_changes':changes if matched else 0}}

    monkeypatch.setattr(accept_native, 'InputIsolationMonitor', Reading)
    monkeypatch.setattr(accept_native, 'run_file', lambda *args:pytest.fail('unexpected application launch'))
    monkeypatch.setattr(accept_native, 'durable_json', lambda *args:pytest.fail('unexpected persistence'))
    summary = accept_native.observe_pointer(0)
    assert summary['sampling_ok'] and phrase in summary['message']


@pytest.fixture
def fake_motion(monkeypatch):
    instances = []

    class Motion:
        closed = False
        matched = True

        def __enter__(self):
            instances.append(self)
            self.changes = []
            return self

        def cursor_changed(self, at, *, previous_sample_at):
            assert not self.closed and previous_sample_at <= at
            self.changes.append(at)

        def __exit__(self, *exc):
            self.closed = True

        def report(self):
            assert self.closed
            count = len(self.changes)
            return {"cursor_changes": count, "device_correlated_changes": count if self.matched else 0}

    monkeypatch.setitem(sys.modules, "flowcraft.diagnostics.pointer_motion", SimpleNamespace(PointerMotion=Motion))
    return instances


@pytest.mark.parametrize("matched", [True, False])
def test_final_adjacent_cursor_sample_is_reported_without_rescuing_isolation(fake_motion, matched):
    sample = InputSnapshot(1, 2, (4000, 5000))
    with InputIsolationMonitor(60, reader=lambda: sample, correlate_pointer_motion=True) as monitor:
        fake_motion[0].matched = matched
        sample = InputSnapshot(3, 2, (4000, 5000))
        monitor._sample()
        sample = InputSnapshot(3, 4, (5000, 5000))

    raw = monitor.report()
    assert not {'baseline','last','cursor_position','focus_hwnd','foreground_hwnd'}.intersection(raw)
    report = accept_native.measurements(raw)
    assert not report["no_input_changes_observed"]
    assert report["pointer_motion"]["cursor_changes"] == 1
    assert report["isolation_diagnostics"] == {
        "user_input_may_have_coincided": matched, "cursor_source_unknown": not matched,
        "foreground_changed": True, "focus_changed": True,
    }


def test_observation_gap_is_unattributed_and_failed_baseline_closes_listener(fake_motion):
    def read():
        if sample is None:
            raise OSError
        return sample

    sample = InputSnapshot(1, 2, (0, 0))
    with InputIsolationMonitor(60, reader=read, correlate_pointer_motion=True) as monitor:
        sample = None
        assert not monitor._sample()
        sample = InputSnapshot(1, 2, (1, 1))
    report = monitor.report()
    assert report["pointer_motion"]["cursor_changes"] == 0
    assert report["isolation_diagnostics"]["cursor_source_unknown"]
    assert not report["no_input_changes_observed"]

    sample = None
    monitor = InputIsolationMonitor(60, reader=read, correlate_pointer_motion=True)
    with pytest.raises(RuntimeError, match="baseline"), monitor:
        pytest.fail("Acceptance started without a baseline")
    assert fake_motion[-1].closed
    assert "pointer_motion" in monitor.report()


def test_nested_native_diagnosis_registers_one_listener(monkeypatch, tmp_path, fake_motion):
    monkeypatch.setattr(accept_native, "BASE", tmp_path)
    monkeypatch.setattr(input_observation, "read_input_snapshot", lambda: InputSnapshot(1, 2, (0, 0)))

    def phase(*unused):
        with InputIsolationMonitor(60) as monitor:
            pass
        return {"task_verified": True, "input_monitor": accept_native.measurements(monitor.report())}

    monkeypatch.setattr(accept_native, "run_case", phase)
    assert "pointer_motion" not in accept_native.diagnose(0)["input_monitor"]
    assert fake_motion == []

    report = accept_native.diagnose(0, correlate_pointer_motion=True)
    assert len(fake_motion) == 1 and fake_motion[0].closed
    assert report["input_monitor"]["pointer_motion"]["cursor_changes"] == 0
    assert all("pointer_motion" not in row["input_monitor"] for row in report["phases"].values())
