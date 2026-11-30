"""Tests for agy_computer_use.input_driver (sandbox-safe, mocked SendInput)."""

from __future__ import annotations

import logging
from pathlib import Path
import threading
import time
from typing import Any

import pytest

from agy_computer_use.config import AppConfig
from agy_computer_use.coords import CoordinateMapper, DisplayGeometry
from agy_computer_use.input_driver import (
    ElevatedTargetError,
    InputActionResult,
    LinuxInputDriver,
    MacOSInputDriver,
    RateLimitExceededError,
    RateLimiter,
    UnapprovedInputError,
    WindowsInputDriver,
    create_input_driver,
    parse_key_combo,
)
from agy_computer_use.killswitch import AbortState


_MOUSEEVENTF_MOVE = 0x0001
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_WHEEL = 0x0800
_MOUSEEVENTF_HWHEEL = 0x1000
_MOUSEEVENTF_ABSOLUTE = 0x8000
_MOUSEEVENTF_VIRTUALDESK = 0x4000

_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004


class FakeClock:
    """Deterministic monotonic clock for rate-limiter tests."""

    def __init__(self, initial: float = 1000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _fail_if_called(_events: list[dict[str, Any]]) -> int:
    raise AssertionError("SendInput must not be called in dry-run or refused mode")


@pytest.mark.parametrize(
    "name,geometry,mode,model_pt,expected_screen",
    [
        (
            "1x_norm",
            DisplayGeometry(origin_x=0, origin_y=0, capture_width=1920, capture_height=1080, dpi_scale=1.0),
            "normalized_1000",
            (500.0, 500.0),
            (960, 540),
        ),
        (
            "1x_pixels",
            DisplayGeometry(origin_x=0, origin_y=0, capture_width=1920, capture_height=1080, dpi_scale=1.0),
            "pixels",
            (640.0, 360.0),
            (960, 540),
        ),
        (
            "1.25x_norm",
            DisplayGeometry(origin_x=0, origin_y=0, capture_width=1920, capture_height=1080, dpi_scale=1.25),
            "normalized_1000",
            (500.0, 500.0),
            (768, 432),
        ),
        (
            "1.25x_pixels",
            DisplayGeometry(origin_x=0, origin_y=0, capture_width=1920, capture_height=1080, dpi_scale=1.25),
            "pixels",
            (640.0, 360.0),
            (768, 432),
        ),
        (
            "neg_multimon_norm",
            DisplayGeometry(origin_x=-1920, origin_y=-200, capture_width=3840, capture_height=1280, dpi_scale=1.0),
            "normalized_1000",
            (500.0, 500.0),
            (0, 440),
        ),
        (
            "neg_multimon_pixels",
            DisplayGeometry(origin_x=-1920, origin_y=-200, capture_width=3840, capture_height=1280, dpi_scale=1.0),
            "pixels",
            (640.0, 213.5),
            (0, 440),
        ),
    ],
)
def test_dry_run_logs_accurate_coords_with_zero_send_input(
    name: str,
    geometry: DisplayGeometry,
    mode: str,
    model_pt: tuple[float, float],
    expected_screen: tuple[int, int],
    caplog: pytest.LogCaptureFixture,
) -> None:
    abort_state = AbortState()
    driver = WindowsInputDriver(
        abort_state,
        send_input_fn=_fail_if_called,
    )
    mapper = CoordinateMapper(geometry, mode=mode)  # type: ignore[arg-type]

    with caplog.at_level(logging.INFO):
        res = driver.click(model_pt[0], model_pt[1], mapper=mapper)

    assert res.status == "dry_run", name
    assert res.action == "click"
    assert res.screen_coords == expected_screen
    assert len(driver.action_log) == 1
    assert f"({expected_screen[0]}, {expected_screen[1]})" in driver.action_log[0]
    assert f"({expected_screen[0]}, {expected_screen[1]})" in caplog.text

    pos = driver.cursor_position(mapper=mapper)
    assert pos.status == "dry_run"
    assert pos.screen_coords == expected_screen
    assert pos.model_coords is not None


def test_virtual_desktop_encoding_negative_origin_multimonitor() -> None:
    abort_state = AbortState()
    sent_batches: list[list[dict[str, Any]]] = []

    def fake_send(events: list[dict[str, Any]]) -> int:
        sent_batches.append(events)
        return len(events)

    geometry = DisplayGeometry(
        origin_x=-1920,
        origin_y=-200,
        capture_width=3840,
        capture_height=1280,
        dpi_scale=1.0,
    )
    mapper = CoordinateMapper(geometry, mode="normalized_1000")

    driver = WindowsInputDriver(
        abort_state,
        dry_run=False,
        allow_unapproved=True,
        send_input_fn=fake_send,
        uipi_check_fn=lambda _x, _y: False,
        virtual_screen_fn=lambda: (-1920, -200, 3840, 1280),
    )

    # Top-left corner: (-1920, -200) -> (0, 0)
    res_tl = driver.move(0.0, 0.0, mapper=mapper)
    assert res_tl.status == "ok"
    assert res_tl.screen_coords == (-1920, -200)
    ev_tl = sent_batches[-1][0]
    assert ev_tl["dx"] == 0
    assert ev_tl["dy"] == 0
    assert ev_tl["dwFlags"] == (_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK)

    # Bottom-right corner: (1919, 1079) -> (65535, 65535)
    res_br = driver.move(1000.0, 1000.0, mapper=mapper)
    assert res_br.status == "ok"
    assert res_br.screen_coords == (1919, 1079)
    ev_br = sent_batches[-1][0]
    assert ev_br["dx"] == 65535
    assert ev_br["dy"] == 65535

    # Middle: (0, 440) -> near 32768
    res_mid = driver.move(500.0, 500.0, mapper=mapper)
    assert res_mid.status == "ok"
    assert res_mid.screen_coords == (0, 440)
    ev_mid = sent_batches[-1][0]
    assert ev_mid["dx"] == round((0 - (-1920)) * 65535 / 3839)
    assert ev_mid["dy"] == round((440 - (-200)) * 65535 / 1279)


def test_refused_when_dry_run_false_and_allow_unapproved_false() -> None:
    abort_state = AbortState()
    driver = WindowsInputDriver(
        abort_state,
        dry_run=False,
        allow_unapproved=False,
        send_input_fn=_fail_if_called,
    )
    mapper = CoordinateMapper(
        DisplayGeometry(capture_width=1920, capture_height=1080),
        mode="normalized_1000",
    )

    expected_error = (
        "Real input injection is disabled until Phase 3 approvals are active. "
        "Set both input.dry_run = false and input.allow_unapproved = true in config.toml."
    )

    for res in [
        driver.move(100, 100, mapper=mapper),
        driver.click(100, 100, mapper=mapper),
        driver.double_click(100, 100, mapper=mapper),
        driver.right_click(100, 100, mapper=mapper),
        driver.drag(100, 100, 200, 200, mapper=mapper),
        driver.scroll(100, 100, 0, -3, mapper=mapper),
        driver.type_text("hello"),
        driver.key_combo("ctrl+c"),
    ]:
        assert res.status == "refused"
        assert res.error == expected_error


def test_loud_warning_at_init_when_live_unapproved(caplog: pytest.LogCaptureFixture) -> None:
    abort_state = AbortState()
    with caplog.at_level(logging.WARNING):
        WindowsInputDriver(
            abort_state,
            dry_run=False,
            allow_unapproved=True,
            send_input_fn=lambda ev: len(ev),
        )
    assert any(
        rec.levelno == logging.WARNING and "LIVE INPUT INJECTION" in rec.message
        for rec in caplog.records
    )


def test_parse_key_combo_valid_and_invalid() -> None:
    mods, key = parse_key_combo("ctrl+shift+t")
    assert mods == [("ctrl", 0x11), ("shift", 0x10)]
    assert key == ("t", ord("T"))

    mods, key = parse_key_combo("alt+f4")
    assert mods == [("alt", 0x12)]
    assert key == ("f4", 0x73)

    mods, key = parse_key_combo("win+d")
    assert mods == [("win", 0x5B)]
    assert key == ("d", ord("D"))

    mods, key = parse_key_combo("cmd+c")
    assert mods == [("win", 0x5B)]
    assert key == ("c", ord("C"))

    mods, key = parse_key_combo("esc")
    assert mods == []
    assert key == ("esc", 0x1B)

    mods, key = parse_key_combo("enter")
    assert mods == []
    assert key == ("enter", 0x0D)

    for bad in ("", "   ", "ctrl+", "+c", "ctrl+unknown_key", "a+b"):
        with pytest.raises(ValueError):
            parse_key_combo(bad)


def test_key_combo_live_and_modifier_release_on_exception_and_abort() -> None:
    abort_state = AbortState()
    events_log: list[dict[str, Any]] = []

    def ok_send(events: list[dict[str, Any]]) -> int:
        events_log.extend(events)
        return len(events)

    driver = WindowsInputDriver(
        abort_state,
        dry_run=False,
        allow_unapproved=True,
        send_input_fn=ok_send,
        uipi_check_fn=lambda _x, _y: False,
    )

    res = driver.key_combo("ctrl+shift+t")
    assert res.status == "ok"
    assert [(e["wVk"], bool(e["dwFlags"] & _KEYEVENTF_KEYUP)) for e in events_log] == [
        (0x11, False),  # ctrl down
        (0x10, False),  # shift down
        (ord("T"), False),  # t down
        (ord("T"), True),  # t up
        (0x10, True),  # shift up (reverse order)
        (0x11, True),  # ctrl up
    ]

    # Case 2: send_input_fn raises mid-combo (on main key) -> modifiers STILL released in reverse order
    events_log.clear()
    call_count = 0

    def failing_mid_combo(events: list[dict[str, Any]]) -> int:
        nonlocal call_count
        call_count += 1
        if call_count == 3:
            raise RuntimeError("mid-combo boom")
        events_log.extend(events)
        return len(events)

    driver_fail = WindowsInputDriver(
        AbortState(),
        dry_run=False,
        allow_unapproved=True,
        send_input_fn=failing_mid_combo,
        uipi_check_fn=lambda _x, _y: False,
    )
    res_err = driver_fail.key_combo("ctrl+shift+t")
    assert res_err.status == "error"
    assert "mid-combo boom" in (res_err.error or "")
    assert [(e["wVk"], bool(e["dwFlags"] & _KEYEVENTF_KEYUP)) for e in events_log] == [
        (0x11, False),
        (0x10, False),
        (0x10, True),  # reverse release
        (0x11, True),
    ]

    # Case 3: abort triggers after modifiers pressed -> modifiers released
    abort_mid = AbortState()
    abort_events: list[dict[str, Any]] = []
    step = 0

    def abort_during_combo(events: list[dict[str, Any]]) -> int:
        nonlocal step
        step += 1
        abort_events.extend(events)
        if step == 2:
            abort_mid.abort(reason="test", source="test")
        return len(events)

    driver_abort = WindowsInputDriver(
        abort_mid,
        dry_run=False,
        allow_unapproved=True,
        send_input_fn=abort_during_combo,
        uipi_check_fn=lambda _x, _y: False,
    )
    res_aborted = driver_abort.key_combo("ctrl+shift+t")
    assert res_aborted.status == "aborted_by_user"
    released = [(e["wVk"], bool(e["dwFlags"] & _KEYEVENTF_KEYUP)) for e in abort_events]
    assert (0x10, True) in released
    assert (0x11, True) in released
    # Verify reverse release order (shift up before ctrl up)
    assert released.index((0x10, True)) < released.index((0x11, True))


def test_drag_abort_mid_flight_and_button_always_released() -> None:
    abort_state = AbortState()
    events_log: list[dict[str, Any]] = []

    def fake_send(events: list[dict[str, Any]]) -> int:
        events_log.extend(events)
        return len(events)

    mapper = CoordinateMapper(
        DisplayGeometry(capture_width=1920, capture_height=1080),
        mode="normalized_1000",
    )
    driver = WindowsInputDriver(
        abort_state,
        dry_run=False,
        allow_unapproved=True,
        drag_duration=5.0,
        drag_steps=50,
        send_input_fn=fake_send,
        uipi_check_fn=lambda _x, _y: False,
        virtual_screen_fn=lambda: (0, 0, 1920, 1080),
    )

    def trigger_abort() -> None:
        time.sleep(0.06)
        abort_state.abort(reason="drag_abort", source="test_thread")

    t = threading.Thread(target=trigger_abort)
    t.start()
    start = time.monotonic()
    res = driver.drag(100, 100, 900, 900, mapper=mapper)
    elapsed = time.monotonic() - start
    t.join(timeout=1.0)

    assert res.status == "aborted_by_user"
    assert elapsed < 0.5
    flags = [e["dwFlags"] for e in events_log]
    assert _MOUSEEVENTF_LEFTDOWN in flags
    assert _MOUSEEVENTF_LEFTUP in flags

    # Error mid-drag also releases button in finally
    err_events: list[dict[str, Any]] = []
    calls = 0

    def fail_on_step(events: list[dict[str, Any]]) -> int:
        nonlocal calls
        calls += 1
        if calls == 4:
            raise RuntimeError("drag step error")
        err_events.extend(events)
        return len(events)

    driver_err = WindowsInputDriver(
        AbortState(),
        dry_run=False,
        allow_unapproved=True,
        drag_duration=0.0,
        drag_steps=5,
        send_input_fn=fail_on_step,
        uipi_check_fn=lambda _x, _y: False,
        virtual_screen_fn=lambda: (0, 0, 1920, 1080),
    )
    res_err = driver_err.drag(100, 100, 500, 500, mapper=mapper, button="right")
    assert res_err.status == "error"
    err_flags = [e["dwFlags"] for e in err_events]
    assert _MOUSEEVENTF_RIGHTDOWN in err_flags
    assert _MOUSEEVENTF_RIGHTUP in err_flags


def test_type_text_unicode_surrogates_newline_chunking_and_abort() -> None:
    abort_state = AbortState()
    batches: list[list[dict[str, Any]]] = []

    def fake_send(events: list[dict[str, Any]]) -> int:
        batches.append(events)
        return len(events)

    driver = WindowsInputDriver(
        abort_state,
        dry_run=False,
        allow_unapproved=True,
        type_chunk_size=3,
        type_chunk_delay=0.0,
        send_input_fn=fake_send,
        uipi_check_fn=lambda _x, _y: False,
    )

    sample = "é你\n🚀a"
    res = driver.type_text(sample)
    assert res.status == "ok"
    assert res.details["chunks"] == 3
    assert len(batches) == 3

    # First chunk: "é你" (Unicode characters kept separate from VK_RETURN)
    chunk1 = batches[0]
    assert chunk1[0]["wScan"] == ord("é")
    assert chunk1[0]["dwFlags"] == _KEYEVENTF_UNICODE
    assert chunk1[1]["dwFlags"] == (_KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP)
    assert chunk1[2]["wScan"] == ord("你")

    # Second chunk: standalone '\n' via VK_RETURN (0x0D)
    chunk2 = batches[1]
    assert len(chunk2) == 2
    assert chunk2[0]["wVk"] == 0x0D
    assert chunk2[0]["dwFlags"] == 0
    assert chunk2[1]["wVk"] == 0x0D
    assert chunk2[1]["dwFlags"] == _KEYEVENTF_KEYUP

    # Third chunk: "🚀a" -> astral surrogate pair (0xD83D, 0xDE80) then 'a'
    chunk3 = batches[2]
    assert chunk3[0]["wScan"] == 0xD83D
    assert chunk3[2]["wScan"] == 0xDE80
    assert chunk3[4]["wScan"] == ord("a")

    # Abort between chunks
    abort2 = AbortState()
    sent_chunks = 0

    def abort_after_first_chunk(events: list[dict[str, Any]]) -> int:
        nonlocal sent_chunks
        sent_chunks += 1
        if sent_chunks == 1:
            abort2.abort(reason="stop_typing", source="test")
        return len(events)

    driver_abort = WindowsInputDriver(
        abort2,
        dry_run=False,
        allow_unapproved=True,
        type_chunk_size=2,
        type_chunk_delay=2.0,
        send_input_fn=abort_after_first_chunk,
        uipi_check_fn=lambda _x, _y: False,
    )
    start = time.monotonic()
    res_abort = driver_abort.type_text("abcdef")
    elapsed = time.monotonic() - start
    assert res_abort.status == "aborted_by_user"
    assert res_abort.details["chunks_sent"] == 1
    assert elapsed < 0.5


def test_scroll_wheel_and_hwheel() -> None:
    events_log: list[dict[str, Any]] = []
    driver = WindowsInputDriver(
        AbortState(),
        dry_run=False,
        allow_unapproved=True,
        send_input_fn=lambda ev: events_log.extend(ev) or len(ev),
        uipi_check_fn=lambda _x, _y: False,
        virtual_screen_fn=lambda: (0, 0, 1920, 1080),
    )
    mapper = CoordinateMapper(
        DisplayGeometry(capture_width=1920, capture_height=1080),
        mode="normalized_1000",
    )
    res = driver.scroll(500, 500, dx=2, dy=-3, mapper=mapper)
    assert res.status == "ok"
    assert events_log[1]["dwFlags"] == _MOUSEEVENTF_WHEEL
    assert events_log[1]["mouseData"] == -360
    assert events_log[2]["dwFlags"] == _MOUSEEVENTF_HWHEEL
    assert events_log[2]["mouseData"] == 240


def test_uipi_elevated_target_and_sendinput_zero_never_silent() -> None:
    expected_uipi = "Target window is elevated; this server is not. Input was not delivered."
    mapper = CoordinateMapper(
        DisplayGeometry(capture_width=1920, capture_height=1080),
        mode="normalized_1000",
    )

    driver_uipi = WindowsInputDriver(
        AbortState(),
        dry_run=False,
        allow_unapproved=True,
        send_input_fn=_fail_if_called,
        uipi_check_fn=lambda _x, _y: True,
    )
    res_uipi = driver_uipi.click(500, 500, mapper=mapper)
    assert res_uipi.status == "error"
    assert res_uipi.error == expected_uipi

    # SendInput returning 0 never fails silently
    driver_zero = WindowsInputDriver(
        AbortState(),
        dry_run=False,
        allow_unapproved=True,
        send_input_fn=lambda _events: 0,
        uipi_check_fn=lambda _x, _y: False,
        virtual_screen_fn=lambda: (0, 0, 1920, 1080),
    )
    res_zero = driver_zero.click(500, 500, mapper=mapper)
    assert res_zero.status == "error"
    assert res_zero.error is not None
    assert "0/" in res_zero.error


def test_rate_limiting_blocks_nth_plus_one_and_resumes_after_60s() -> None:
    clock = FakeClock(initial=100.0)
    abort_state = AbortState()
    driver = WindowsInputDriver(
        abort_state,
        dry_run=True,
        max_actions_per_minute=3,
        clock=clock,
    )
    mapper = CoordinateMapper(
        DisplayGeometry(capture_width=1920, capture_height=1080),
        mode="normalized_1000",
    )

    for _ in range(3):
        res = driver.move(100, 100, mapper=mapper)
        assert res.status == "dry_run"

    # 4th call within 60s is blocked
    blocked = driver.click(100, 100, mapper=mapper)
    assert blocked.status == "rate_limited"
    assert blocked.error is not None

    # Read-only cursor_position does NOT hit rate limiter
    pos = driver.cursor_position(mapper=mapper)
    assert pos.status == "dry_run"

    # Advance 59s -> still blocked
    clock.advance(59.0)
    assert driver.click(100, 100, mapper=mapper).status == "rate_limited"

    # Advance 1s (60s total) -> resumes
    clock.advance(1.0)
    resumed = driver.click(100, 100, mapper=mapper)
    assert resumed.status == "dry_run"

    # Abort checked FIRST before rate limit
    limiter = RateLimiter(max_actions_per_minute=1, clock=clock)
    limiter.check_and_record()
    with pytest.raises(RateLimitExceededError):
        limiter.check_and_record()

    abort_state.abort(reason="abort_first", source="test")
    aborted = driver.move(100, 100, mapper=mapper)
    assert aborted.status == "aborted_by_user"


def test_macos_and_linux_stubs_raise_not_implemented() -> None:
    mapper = CoordinateMapper(
        DisplayGeometry(capture_width=1920, capture_height=1080),
        mode="normalized_1000",
    )
    for stub in (MacOSInputDriver(), LinuxInputDriver()):
        with pytest.raises(NotImplementedError):
            stub.move(10, 10, mapper=mapper)
        with pytest.raises(NotImplementedError):
            stub.click(10, 10, mapper=mapper)
        with pytest.raises(NotImplementedError):
            stub.double_click(10, 10, mapper=mapper)
        with pytest.raises(NotImplementedError):
            stub.right_click(10, 10, mapper=mapper)
        with pytest.raises(NotImplementedError):
            stub.drag(10, 10, 20, 20, mapper=mapper)
        with pytest.raises(NotImplementedError):
            stub.scroll(10, 10, 0, 1, mapper=mapper)
        with pytest.raises(NotImplementedError):
            stub.type_text("hi")
        with pytest.raises(NotImplementedError):
            stub.key_combo("esc")
        with pytest.raises(NotImplementedError):
            stub.cursor_position(mapper=mapper)


def test_create_input_driver_and_exceptions() -> None:
    cfg = AppConfig()
    abort_state = AbortState()
    driver = create_input_driver(cfg, abort_state, send_input_fn=_fail_if_called)
    assert isinstance(driver, WindowsInputDriver)

    assert isinstance(create_input_driver(cfg, abort_state, driver="macos"), MacOSInputDriver)
    assert isinstance(create_input_driver(cfg, abort_state, driver="linux"), LinuxInputDriver)

    assert issubclass(RateLimitExceededError, RuntimeError)
    assert issubclass(ElevatedTargetError, PermissionError)
    assert issubclass(UnapprovedInputError, PermissionError)
    assert InputActionResult(status="ok", action="move").details == {}


def test_input_driver_has_zero_forbidden_coordinate_math() -> None:
    source = Path(r"d:\t\agy_computer_use\input_driver.py").read_text(encoding="utf-8")
    lower = source.lower()
    for forbidden in ("dpi", "scale", "* 1000", "/ 1000"):
        assert forbidden not in lower, f"Forbidden token {forbidden!r} found in input_driver.py"
