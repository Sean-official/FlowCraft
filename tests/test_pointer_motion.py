"""Exercise timing, packet filtering, and teardown without Windows input."""

import ctypes as ct
import threading
from types import SimpleNamespace

import pytest

from flowcraft.diagnostics import pointer_motion as pm


@pytest.fixture
def listener(monkeypatch):
    calls = []
    settings = SimpleNamespace(open_fails=False, pump_fails=False, released=True)

    class FakeWindow:
        registration_displaced = False

        def open(self):
            calls.append(("open", threading.get_ident()))
            if settings.open_fails:
                raise OSError("listener unavailable")

        def pump(self, stop, movement, expire):
            if settings.pump_fails:
                raise OSError("read failed")
            stop.wait()

        def close(self):
            calls.append(("close", threading.get_ident()))
            return settings.released

    monkeypatch.setattr(pm, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(pm, "_RawMouseWindow", FakeWindow)
    return calls, settings


@pytest.mark.parametrize(
    ("device_reports", "changes", "matches", "classification"),
    [
        ((), (), 0, "no_cursor_changes"),
        ((15,), ((10, 20),), 1, "device_correlated"),
        ((15,), ((20, 30),), 0, "unmatched"),
    ],
)
def test_classification_on_adjacent_samples(listener, device_reports, changes, matches, classification):
    with pm.PointerMotion() as motion:
        for event in device_reports:
            motion._device_moved(event, event)
        for previous, current in changes:
            motion.cursor_changed(current / 1000, previous_sample_at=previous / 1000)

    assert motion.report() == {
        "status": "available",
        "classification": classification,
        "cursor_changes": len(changes),
        "device_correlated_changes": matches,
        "unmatched_changes": len(changes) - matches,
        "release_confirmed": True,
    }
    assert not motion._worker.is_alive()
    assert listener[0] == [("open", motion._worker.ident), ("close", motion._worker.ident)]
    assert motion._worker.ident != threading.get_ident()


def test_out_of_order_delivery_matches_only_its_polling_interval(listener):
    with pm.PointerMotion() as motion:
        motion._device_moved(25, 25)
        motion.cursor_changed(0.020, previous_sample_at=0.010)
        motion._device_moved(15, 26)
        motion.cursor_changed(0.030, previous_sample_at=0.020)
        motion.cursor_changed(0.040, previous_sample_at=0.030)

        motion._device_moved(45, 45)
        motion._expire(1_000)
        assert not motion._recent and not motion._pending
        motion.cursor_changed(1.000, previous_sample_at=0.040)

    report = motion.report()
    assert report["classification"] == "mixed"
    assert report["cursor_changes"] == 4
    assert report["device_correlated_changes"] == report["unmatched_changes"] == 2
    assert not motion._recent and not motion._pending


def test_existing_observer_keeps_exclusive_listener(listener):
    with pm.PointerMotion() as first, pm.PointerMotion() as second:
        assert first.report()["status"] == "available"
        assert second.report()["classification"] == "unavailable"
        assert not second._worker.is_alive()
    assert [call for call, _ in listener[0]] == ["open", "close"]


@pytest.mark.parametrize("failure", ["open_fails", "pump_fails", "released"])
def test_listener_failures_degrade_and_join(listener, failure):
    calls, settings = listener
    setattr(settings, failure, failure != "released")
    with pm.PointerMotion() as motion:
        motion.cursor_changed(0.020, previous_sample_at=0.010)

    result = motion.report()
    assert result["status"] == result["classification"] == "unavailable"
    assert result["cursor_changes"] == 1
    assert result["device_correlated_changes"] is result["unmatched_changes"] is None
    assert result["release_confirmed"] == (failure != "released")
    assert not motion._worker.is_alive()
    assert [call for call, _ in calls] == ["open", "close"]


def test_non_windows_keeps_known_cursor_count(monkeypatch):
    monkeypatch.setattr(pm, "sys", SimpleNamespace(platform="linux"))
    with pm.PointerMotion() as motion:
        motion.cursor_changed(1.1, previous_sample_at=1.0)
    assert motion.report() == {
        "status": "unavailable",
        "classification": "unavailable",
        "cursor_changes": 1,
        "device_correlated_changes": None,
        "unmatched_changes": None,
    }
    assert motion._worker is None


@pytest.fixture
def raw_mouse_packet():
    packet = pm._MouseInput()
    packet.header.size = ct.sizeof(packet)
    calls = []

    def read(handle, command, output, size, header_size):
        calls.append(command)
        assert header_size == ct.sizeof(packet.header)
        source = packet.header if command == pm._RID_HEADER else packet
        assert ct.cast(size, ct.POINTER(ct.c_uint32)).contents.value >= ct.sizeof(source)
        ct.memmove(output, ct.byref(source), ct.sizeof(source))
        return ct.sizeof(source)

    return packet, read, calls


@pytest.mark.parametrize(
    ("kind", "flags", "delta", "expected"),
    [
        (0, 0, -2, True),
        (0, 0, 0, False),
        (0, pm._MOUSE_MOVE_ABSOLUTE, 20, False),
        (1, 0, 20, False),
        (2, 0, 20, False),
    ],
)
def test_only_relative_mouse_motion_is_read(raw_mouse_packet, kind, flags, delta, expected):
    packet, read, calls = raw_mouse_packet
    packet.header.kind = kind
    packet.mouse.flags = flags
    packet.mouse.y_delta = delta
    packet.mouse._unused_buttons[0] = 1
    assert packet.header._unused_device is None
    assert pm._motion_packet(read, 1) is expected
    assert calls == ([pm._RID_HEADER] if kind else [pm._RID_HEADER, pm._RID_INPUT])


@pytest.fixture
def raw_window():
    window = object.__new__(pm._RawMouseWindow)
    window._window = None
    window._registered = window.registration_displaced = False
    registrations = []
    requests = []
    destroyed = []

    def create(*args):
        assert args[8] == pm._HWND_MESSAGE
        return 123

    def register(request, length, size):
        assert length == 1 and size == ct.sizeof(pm._RawInputDevice)
        device = ct.cast(request, ct.POINTER(pm._RawInputDevice)).contents
        requests.append((device.usage_page, device.usage, device.flags, device.window))
        registrations[:] = [row for row in registrations if row.usage != device.usage]
        if device.flags == pm._RIDEV_INPUTSINK:
            registrations.append(pm._RawInputDevice(*requests[-1]))
        return True

    window._create = create
    window._destroy = lambda handle: destroyed.append(handle) or True
    window._register = register
    window._registrations = lambda: registrations
    return window, registrations, requests, destroyed


@pytest.mark.parametrize(("usage", "flags"), [(pm._MOUSE, 0), (0, pm._RIDEV_PAGEONLY)])
def test_existing_conflicting_registration_is_untouched(raw_window, usage, flags):
    window, registrations, requests, destroyed = raw_window
    existing = pm._RawInputDevice(pm._GENERIC_DESKTOP, usage, flags, 800)
    registrations.append(existing)
    with pytest.raises(OSError, match="already registered"):
        window.open()
    assert window.close()
    assert registrations == [existing]
    assert requests == []
    assert destroyed == [123]


@pytest.mark.parametrize("displaced", [False, True])
def test_unregisters_only_its_mouse_registration(raw_window, displaced):
    window, registrations, requests, destroyed = raw_window
    keyboard = pm._RawInputDevice(pm._GENERIC_DESKTOP, 6, 0, 900)
    registrations.append(keyboard)
    window.open()
    assert requests == [(pm._GENERIC_DESKTOP, pm._MOUSE, pm._RIDEV_INPUTSINK, 123)]
    if displaced:
        registrations[-1].window = 456
    assert window.close()
    assert window.registration_displaced is displaced
    assert registrations[0] is keyboard
    if displaced:
        assert len(requests) == 1 and registrations[-1].window == 456
    else:
        assert requests[-1] == (pm._GENERIC_DESKTOP, pm._MOUSE, pm._RIDEV_REMOVE, None)
        assert registrations == [keyboard]
    assert destroyed == [123]


@pytest.mark.parametrize("malformed", [False, True])
def test_input_queue_timestamp_wrap_and_cleanup(raw_window, raw_mouse_packet, malformed):
    window, _, _, _ = raw_window
    packet, read, _ = raw_mouse_packet
    movement = []
    defaulted = []
    window._window = 123
    window._read = (lambda *args: pm._UINT_MAX) if malformed else read
    window._clock = lambda: (1 << 32) + 5
    window._default = lambda *args: defaulted.append(args)
    packet.mouse.x_delta = 1

    def peek(output, hwnd, begin, end, flags):
        assert (hwnd, begin, end, flags) == (123, pm._WM_INPUT, pm._WM_INPUT, pm._PM_REMOVE)
        message = ct.cast(output, ct.POINTER(pm._Message)).contents
        message.message = pm._WM_INPUT
        message.lparam = 600
        message.time = pm._UINT_MAX - 9
        return True

    window._peek = peek

    def record(at, received):
        movement.append((at, received))

    if malformed:
        with pytest.raises(OSError, match="header"):
            window._receive(pm._Message(), record)
        assert movement == []
    else:
        assert window._receive(pm._Message(), record)
        assert movement == [(pm._UINT_MAX - 9, (1 << 32) + 5)]
    assert defaulted == [(123, pm._WM_INPUT, 0, 600)]
