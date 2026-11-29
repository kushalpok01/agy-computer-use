"""Tests for agy_computer_use.killswitch (sandbox-safe, no live OS hardware input)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import threading
import time
from typing import Any, Callable

from pynput.keyboard import Key, KeyCode
import pytest

from agy_computer_use.killswitch import (
    AbortedByUserError,
    AbortState,
    KillSwitch,
    normalize_pynput_key,
    release_all_inputs_windows,
)


class FakeListener(threading.Thread):
    """Deterministic fake listener mimicking pynput.keyboard.Listener."""

    def __init__(
        self,
        on_press: Callable[[Any], None] | None = None,
        on_release: Callable[[Any], None] | None = None,
    ) -> None:
        super().__init__(name="FakeKillSwitchListener")
        self.on_press = on_press
        self.on_release = on_release
        self.started = False
        self.stopped = False
        self.joined = False
        self._stop_event = threading.Event()

    def run(self) -> None:
        self.started = True
        self._stop_event.wait(timeout=5.0)

    def stop(self) -> None:
        self.stopped = True
        self._stop_event.set()

    def join(self, timeout: float | None = None) -> None:
        self.joined = True
        super().join(timeout=timeout)


def test_abort_state_thread_safety_and_metadata() -> None:
    state = AbortState()
    assert not state.is_aborted()
    assert not state.event.is_set()
    state.check()  # should not raise

    callback_calls: list[str] = []
    state.register_release_callback(lambda: callback_calls.append("cb1"))

    def failing_cb() -> None:
        callback_calls.append("failing")
        raise RuntimeError("boom")

    state.register_release_callback(failing_cb)
    state.register_release_callback(lambda: callback_calls.append("cb2"))

    barrier = threading.Barrier(8)
    results: list[bool] = []
    results_lock = threading.Lock()

    def worker(idx: int) -> None:
        barrier.wait(timeout=2.0)
        aborted = state.abort(reason="concurrent_test", source=f"thread-{idx}")
        with results_lock:
            results.append(aborted)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=2.0)

    assert results.count(True) == 1
    assert results.count(False) == 7
    assert state.is_aborted()
    assert state.event.is_set()

    # Every callback ran once despite failing_cb raising
    assert callback_calls == ["cb1", "failing", "cb2"]

    payload = state.aborted_result()
    assert payload["status"] == "aborted_by_user"
    assert payload["reason"] == "concurrent_test"
    assert payload["source"].startswith("thread-")
    # ISO 8601 UTC timestamp parses cleanly
    parsed_dt = datetime.fromisoformat(payload["aborted_at"])
    assert parsed_dt.tzinfo is not None

    with pytest.raises(AbortedByUserError):
        state.check()

    # Secret token must never leak into tool payload or repr
    assert state._internal_reset_token not in repr(state)
    assert state._internal_reset_token not in str(payload)


def test_abort_state_wait_wakes_immediately() -> None:
    state = AbortState()

    def trigger_soon() -> None:
        time.sleep(0.05)
        state.abort(reason="wakeup_test", source="timer")

    t = threading.Thread(target=trigger_soon)
    t.start()
    start = time.monotonic()
    woke = state.wait(timeout=5.0)
    elapsed = time.monotonic() - start
    t.join(timeout=1.0)

    assert woke is True
    assert elapsed < 0.5


def test_abort_state_unregister_callback() -> None:
    state = AbortState()
    called: list[str] = []

    def cb() -> None:
        called.append("ran")

    state.register_release_callback(cb)
    state.unregister_release_callback(cb)
    state.unregister_release_callback(cb)  # idempotent

    assert state.abort() is True
    assert called == []


def test_abort_state_reset_authorization_and_external_token(tmp_path: Path) -> None:
    # Internal token mode
    state = AbortState()
    state.abort(reason="test", source="unit")
    assert state.is_aborted()

    with pytest.raises(PermissionError):
        state.reset()
    with pytest.raises(PermissionError):
        state.reset(confirmation_token="invalid-token")
    with pytest.raises(PermissionError):
        state.reset(confirmation_token="")
    assert state.is_aborted()

    state.reset(authorized=True)
    assert not state.is_aborted()
    assert state.aborted_result()["reason"] is None

    # External token file mode
    token_file = tmp_path / "reset.token"
    token_file.write_text("  super-secret-operator-token\n", encoding="utf-8")
    ext_state = AbortState(reset_token_file=token_file)
    ext_state.abort(reason="hotkey", source="esc")

    with pytest.raises(PermissionError):
        ext_state.reset()
    with pytest.raises(PermissionError):
        ext_state.reset(confirmation_token="wrong")
    assert ext_state.is_aborted()

    ext_state.reset(confirmation_token="super-secret-operator-token")
    assert not ext_state.is_aborted()

    # Missing external token file rejects token-based reset
    missing_file = tmp_path / "does_not_exist.token"
    missing_state = AbortState(reset_token_file=missing_file)
    missing_state.abort()
    with pytest.raises(PermissionError):
        missing_state.reset(confirmation_token="anything")
    missing_state.reset(authorized=True)
    assert not missing_state.is_aborted()


def test_release_all_inputs_windows_dry_run(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_send_input(*args: Any, **kwargs: Any) -> int:
        raise AssertionError("Win32 SendInput must not be called when send_hardware_events=False")

    monkeypatch.setattr("ctypes.WinDLL", fail_send_input)

    released = release_all_inputs_windows(send_hardware_events=False)
    expected = [
        "Ctrl",
        "LCtrl",
        "RCtrl",
        "Shift",
        "LShift",
        "RShift",
        "Alt",
        "LAlt",
        "RAlt",
        "LWin",
        "RWin",
        "Left",
        "Right",
        "Middle",
    ]
    assert released == expected


def test_normalize_pynput_key_handles_windows_ctrl_shift_quirk() -> None:
    assert normalize_pynput_key(Key.esc) == "esc"
    assert normalize_pynput_key(Key.ctrl_l) == "ctrl"
    assert normalize_pynput_key(Key.ctrl_r) == "ctrl"
    assert normalize_pynput_key(Key.shift_l) == "shift"
    assert normalize_pynput_key(Key.shift_r) == "shift"
    assert normalize_pynput_key(Key.alt_l) == "alt"
    assert normalize_pynput_key(Key.alt_r) == "alt"
    assert normalize_pynput_key(Key.alt_gr) == "alt"
    assert normalize_pynput_key(Key.cmd) == "win"
    assert normalize_pynput_key(Key.cmd_r) == "win"

    # Windows Ctrl+Shift+Q produces vk=81 ('Q') and char='\x11'
    assert normalize_pynput_key(KeyCode(vk=81, char="\x11")) == "q"
    assert normalize_pynput_key(KeyCode(vk=49, char="!")) == "1"
    assert normalize_pynput_key(KeyCode.from_char("Q")) == "q"


def test_killswitch_triggers_on_esc_and_ctrl_shift_q() -> None:
    # 1. Primary key: Esc
    state1 = AbortState()
    release_hits: list[str] = []
    state1.register_release_callback(lambda: release_hits.append("released"))

    ks1 = KillSwitch(state1, release_hardware_inputs=False)
    ks1.handle_key_press(Key.esc)
    assert state1.is_aborted()
    assert state1.aborted_result()["source"] == "hotkey:esc"
    assert release_hits == ["released"]

    # 2. Secondary combo: Ctrl+Shift+Q with Windows KeyCode(vk=81, char='\x11')
    state2 = AbortState()
    release_hits2: list[str] = []
    state2.register_release_callback(lambda: release_hits2.append("released"))

    ks2 = KillSwitch(state2, release_hardware_inputs=False)
    ks2.handle_key_press(Key.ctrl_l)
    ks2.handle_key_press(Key.shift_l)
    assert not state2.is_aborted()

    ks2.handle_key_press(KeyCode(vk=81, char="\x11"))
    assert state2.is_aborted()
    assert state2.aborted_result()["source"] == "hotkey:ctrl+shift+q"
    assert release_hits2 == ["released"]

    # Releasing keys clears tracked state so Q alone after reset does not re-trigger
    ks2.handle_key_release(KeyCode(vk=81, char="\x11"))
    ks2.handle_key_release(Key.shift_l)
    ks2.handle_key_release(Key.ctrl_l)
    state2.reset(authorized=True)
    ks2.handle_key_press(KeyCode.from_char("q"))
    assert not state2.is_aborted()


def test_killswitch_listener_lifecycle_with_fake_factory() -> None:
    created_listeners: list[FakeListener] = []

    def fake_factory(on_press: Any, on_release: Any) -> FakeListener:
        listener = FakeListener(on_press=on_press, on_release=on_release)
        created_listeners.append(listener)
        return listener

    state = AbortState()
    ks = KillSwitch(state, release_hardware_inputs=False, listener_factory=fake_factory)

    with ks as active_ks:
        assert active_ks is ks
        assert len(created_listeners) == 1
        listener = created_listeners[0]
        assert listener.daemon is True
        # Idempotent start while already alive
        ks.start()
        assert len(created_listeners) == 1
        # Simulate listener delivering Esc
        assert listener.on_press is not None
        listener.on_press(Key.esc)
        assert state.is_aborted()

    assert listener.stopped is True
    assert listener.joined is True
    assert not listener.is_alive()


def test_simulated_long_drag_aborted_mid_flight() -> None:
    state = AbortState()
    ks = KillSwitch(state, release_hardware_inputs=False)

    total_duration = 2.0
    steps = 40
    step_delay = total_duration / steps

    mouse_button_held = True
    released_inputs: list[str] = []
    aborted_caught = False
    steps_completed = 0

    def fire_killswitch() -> None:
        time.sleep(0.06)
        ks.handle_key_press(Key.ctrl_l)
        ks.handle_key_press(Key.shift_r)
        ks.handle_key_press(KeyCode(vk=81, char="\x11"))

    killer = threading.Thread(target=fire_killswitch)
    start = time.monotonic()
    killer.start()

    try:
        for _ in range(steps):
            state.check()
            if state.wait(step_delay):
                state.check()
            steps_completed += 1
    except AbortedByUserError:
        aborted_caught = True
    finally:
        if mouse_button_held:
            released_inputs = release_all_inputs_windows(send_hardware_events=False)
            mouse_button_held = False

    elapsed = time.monotonic() - start
    killer.join(timeout=1.0)

    assert aborted_caught is True
    assert state.is_aborted()
    assert elapsed < 0.5
    assert steps_completed < steps
    assert mouse_button_held is False
    assert "Left" in released_inputs
