"""Comprehensive tests for agy_computer_use.server (sandbox-safe, mocked capture & SendInput)."""

from __future__ import annotations

import asyncio
import base64
from io import BytesIO
import json
import logging
from pathlib import Path
import sys
import threading
import time
from typing import Any, Sequence

from mcp.types import CallToolResult, ImageContent, TextContent
from mss.exception import ScreenShotError
from PIL import Image
from pydantic import ValidationError
import pytest

from agy_computer_use.approvals import (
    ApprovalManager,
    ApprovalPrompt,
    GrantedTier,
    WindowIsolator,
)
from agy_computer_use.audit import AuditLogger, FocusedFieldInfo
from agy_computer_use.capture import CaptureResult, WindowRect
from agy_computer_use.config import AppConfig, CaptureConfig, InputConfig, SafetyConfig
from agy_computer_use.coords import CoordinateMapper, CoordinateMode, DisplayGeometry
from agy_computer_use.input_driver import WindowsInputDriver
from agy_computer_use.killswitch import AbortState, KillSwitch
from agy_computer_use.lock import SessionLock
from agy_computer_use.server import (
    ClickArgs,
    ComputerUseService,
    DragArgs,
    EmptyArgs,
    KeyArgs,
    PointArgs,
    RequestAppAccessArgs,
    ScrollArgs,
    TOOL_NAMES,
    TypeTextArgs,
    WaitArgs,
    ZoomArgs,
    create_server,
    main,
)


def _default_windows() -> list[WindowRect]:
    return [
        WindowRect(
            hwnd=1001,
            pid=4242,
            process_name="notepad.exe",
            title="Untitled - Notepad",
            left=0,
            top=0,
            right=1920,
            bottom=1080,
            z_order=0,
        )
    ]


class FakeScreenCapture:
    """Deterministic ScreenCapture stand-in returning real PNG/JPEG bytes and CoordinateMapper."""

    def __init__(
        self,
        geometry: DisplayGeometry | None = None,
        coordinate_mode: CoordinateMode = "normalized_1000",
        max_long_edge: int = 1280,
        image_format: str = "PNG",
        fail_capture: bool = False,
        change_each_frame: bool = False,
    ) -> None:
        self.geometry = geometry or DisplayGeometry(
            origin_x=0,
            origin_y=0,
            capture_width=1920,
            capture_height=1080,
            dpi_scale=1.0,
            display_dpi_scale=1.0,
        )
        self.coordinate_mode: CoordinateMode = coordinate_mode
        self.max_long_edge = max_long_edge
        self.image_format = image_format
        self.fail_capture = fail_capture
        self.change_each_frame = change_each_frame
        self.frame_seq = 0
        self.capture_calls = 0
        self.zoom_calls: list[tuple[float, float, float, float]] = []
        self.excluded_hwnds_history: list[set[int]] = []

    def get_geometry(self) -> DisplayGeometry:
        return self.geometry

    def _next_color(self) -> tuple[int, int, int]:
        if not self.change_each_frame:
            return (32, 96, 180)
        self.frame_seq += 1
        return ((32 + self.frame_seq * 17) % 255, (96 + self.frame_seq * 23) % 255, 180)

    def _encode_image(self, width: int, height: int) -> tuple[bytes, str]:
        img = Image.new("RGB", (width, height), self._next_color())
        buf = BytesIO()
        if self.image_format == "JPEG":
            img.save(buf, format="JPEG", quality=85)
            return buf.getvalue(), "image/jpeg"
        img.save(buf, format="PNG")
        return buf.getvalue(), "image/png"

    def capture(
        self,
        monitor_index: int | None = None,
        excluded_hwnds: set[int] | None = None,
        excluded_processes: set[str] | None = None,
        include_always_excluded: bool = True,
        windows: Sequence[WindowRect] | None = None,
    ) -> CaptureResult:
        del monitor_index, excluded_processes, include_always_excluded, windows
        self.capture_calls += 1
        self.excluded_hwnds_history.append(set(excluded_hwnds) if excluded_hwnds else set())
        if self.fail_capture:
            raise ScreenShotError("BitBlt: Access is denied.")
        mapper = CoordinateMapper(
            self.geometry,
            mode=self.coordinate_mode,
            max_long_edge=self.max_long_edge,
        )
        image_bytes, mime_type = self._encode_image(mapper.model_width, mapper.model_height)
        meta = mapper.metadata(timestamp="2026-11-28T15:00:00+00:00")
        meta["image_format"] = self.image_format
        meta["excluded_window_count"] = len(excluded_hwnds) if excluded_hwnds else 0
        return CaptureResult(
            image_bytes=image_bytes,
            mime_type=mime_type,
            metadata=meta,
            mapper=mapper,
            excluded_window_count=len(excluded_hwnds) if excluded_hwnds else 0,
        )

    def zoom(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        monitor_index: int | None = None,
        excluded_hwnds: set[int] | None = None,
        excluded_processes: set[str] | None = None,
        include_always_excluded: bool = True,
        windows: Sequence[WindowRect] | None = None,
    ) -> CaptureResult:
        del monitor_index, excluded_processes, include_always_excluded, windows
        self.zoom_calls.append((x1, y1, x2, y2))
        self.excluded_hwnds_history.append(set(excluded_hwnds) if excluded_hwnds else set())
        if self.fail_capture:
            raise ScreenShotError("BitBlt: Access is denied.")
        mapper = CoordinateMapper(
            self.geometry,
            mode=self.coordinate_mode,
            max_long_edge=self.max_long_edge,
        )
        crop_box = mapper.model_box_to_capture_box(x1, y1, x2, y2)
        crop_w = crop_box[2] - crop_box[0]
        crop_h = crop_box[3] - crop_box[1]
        zw, zh = mapper.zoom_dimensions(crop_w, crop_h)
        image_bytes, mime_type = self._encode_image(zw, zh)
        meta = mapper.zoom_metadata(
            crop_box=crop_box,
            zoomed_width=zw,
            zoomed_height=zh,
            crop_box_model=[x1, y1, x2, y2],
            timestamp="2026-11-28T15:00:01+00:00",
        )
        meta["image_format"] = self.image_format
        meta["excluded_window_count"] = len(excluded_hwnds) if excluded_hwnds else 0
        return CaptureResult(
            image_bytes=image_bytes,
            mime_type=mime_type,
            metadata=meta,
            mapper=mapper,
            excluded_window_count=len(excluded_hwnds) if excluded_hwnds else 0,
        )


def _make_test_stack(
    tmp_path: Path,
    *,
    coordinate_mode: CoordinateMode = "normalized_1000",
    dry_run: bool = True,
    allow_unapproved: bool = False,
    max_actions_per_minute: int = 30,
    max_approval_prompts_per_minute: int = 6,
    max_actions_without_change: int = 5,
    post_action_delay: float = 0.0,
    image_format: str = "PNG",
    fail_capture: bool = False,
    change_each_frame: bool = False,
    window_isolation_mode: str = "mask",
    auto_prompt: bool = True,
    clock: Any = time.monotonic,
    send_input_fn: Any = None,
    uipi_check_fn: Any = None,
    get_cursor_pos_fn: Any = None,
    windows: list[WindowRect] | None = None,
    dialog_fn: Any = None,
    foreground_hwnd_fn: Any = None,
    show_window_fn: Any = None,
    focused_field_fn: Any = None,
    preapprove: tuple[str, GrantedTier] | None = ("notepad.exe", "full"),
    enforce_lock: bool = False,
    self_ancestor_pids: set[int] | None = None,
    always_exclude_processes: list[str] | None = None,
) -> tuple[Any, ComputerUseService, FakeScreenCapture, list[list[dict[str, Any]]]]:
    dispatched: list[list[dict[str, Any]]] = []

    def _default_send_input(events: list[dict[str, Any]]) -> int:
        dispatched.append(events)
        return len(events)

    lock_path = tmp_path / "session.lock"
    audit_path = tmp_path / "audit.jsonl"
    startup_log_path = tmp_path / "server_startup.log"

    capture_kwargs: dict[str, Any] = {
        "coordinate_mode": coordinate_mode,
        "max_long_edge": 1280,
        "image_format": image_format,
    }
    if always_exclude_processes is not None:
        capture_kwargs["always_exclude_processes"] = always_exclude_processes

    config = AppConfig(
        capture=CaptureConfig(**capture_kwargs),
        safety=SafetyConfig(
            max_actions_per_minute=max_actions_per_minute,
            max_approval_prompts_per_minute=max_approval_prompts_per_minute,
            max_actions_without_change=max_actions_without_change,
            window_isolation_mode=window_isolation_mode,  # type: ignore[arg-type]
            lock_file=str(lock_path),
            audit_log_path=str(audit_path),
            startup_log_path=str(startup_log_path),
            auto_prompt_on_first_action=auto_prompt,
        ),
        input=InputConfig(
            dry_run=dry_run,
            allow_unapproved=allow_unapproved,
            drag_duration=0.0,
            drag_steps=2,
            type_chunk_delay=0.0,
            post_action_delay=post_action_delay,
        ),
    )
    win_list = _default_windows() if windows is None else windows
    default_fg_hwnd = win_list[0].hwnd if win_list else 0

    abort_state = AbortState()
    killswitch = KillSwitch(abort_state, listener_factory=lambda **kw: None)
    capture = FakeScreenCapture(
        coordinate_mode=coordinate_mode,
        image_format=image_format,
        fail_capture=fail_capture,
        change_each_frame=change_each_frame,
    )
    driver = WindowsInputDriver(
        abort_state,
        dry_run=dry_run,
        allow_unapproved=allow_unapproved,
        max_actions_per_minute=max_actions_per_minute,
        drag_duration=0.0,
        drag_steps=2,
        type_chunk_delay=0.0,
        send_input_fn=send_input_fn or _default_send_input,
        uipi_check_fn=uipi_check_fn or (lambda _x, _y: False),
        get_cursor_pos_fn=get_cursor_pos_fn or (lambda: (960, 540)),
        virtual_screen_fn=lambda: (0, 0, 1920, 1080),
    )
    approval_manager = ApprovalManager(
        always_exclude_processes=config.capture.always_exclude_processes,
        dialog_fn=dialog_fn or (lambda _p: False),
        self_ancestor_pids=self_ancestor_pids,
        auto_prompt=auto_prompt,
        foreground_hwnd_fn=foreground_hwnd_fn or (lambda: default_fg_hwnd),
        max_prompts_per_minute=max_approval_prompts_per_minute,
        clock=clock,
    )
    if preapprove is not None:
        orig_dialog = approval_manager._dialog_fn
        approval_manager._dialog_fn = lambda _p: True
        approval_manager.request_app_access(preapprove[0], preapprove[1])
        approval_manager._dialog_fn = orig_dialog

    window_isolator = WindowIsolator(
        approval_manager,
        mode=config.safety.window_isolation_mode,
        show_window_fn=show_window_fn,
    )
    session_lock = SessionLock(lock_path=lock_path)
    audit_logger = AuditLogger(
        audit_path,
        focused_field_fn=focused_field_fn or (lambda: FocusedFieldInfo()),
    )

    service = ComputerUseService(
        config=config,
        capture=capture,  # type: ignore[arg-type]
        abort_state=abort_state,
        killswitch=killswitch,
        driver=driver,
        approval_manager=approval_manager,
        window_isolator=window_isolator,
        session_lock=session_lock,
        audit_logger=audit_logger,
        windows_provider=lambda: list(win_list),
        enforce_lock=enforce_lock,
    )
    mcp_server, _ = create_server(config=config, service=service)
    return mcp_server, service, capture, dispatched


def _parse_text_json(result: CallToolResult) -> dict[str, Any]:
    text_items = [item for item in result.content if isinstance(item, TextContent)]
    assert len(text_items) == 1
    return json.loads(text_items[0].text)


def _extract_screenshot_meta(payload: dict[str, Any]) -> dict[str, Any]:
    return payload["screenshot"] if "screenshot" in payload else payload


def test_list_tools_exact_15_and_no_reset_tool(tmp_path: Path) -> None:
    mcp_server, _, _, _ = _make_test_stack(tmp_path, coordinate_mode="normalized_1000")
    tools = asyncio.run(mcp_server.list_tools())
    names = [t.name for t in tools]
    assert set(names) == set(TOOL_NAMES)
    assert len(names) == 15
    assert not any("reset" in n.lower() for n in names)

    for tool in tools:
        desc = (tool.description or "").lower()
        assert "0-1000" in desc, f"{tool.name} description missing 0-1000"
        assert "top-left" in desc, f"{tool.name} description missing top-left"
        assert "untrusted data" in desc, f"{tool.name} description missing untrusted data notice"


def test_tool_descriptions_pixels_mode(tmp_path: Path) -> None:
    mcp_server, _, _, _ = _make_test_stack(tmp_path, coordinate_mode="pixels")
    tools = asyncio.run(mcp_server.list_tools())
    assert len(tools) == 15
    for tool in tools:
        desc = (tool.description or "").lower()
        assert "downscaled image pixels" in desc
        assert "top-left" in desc
        assert "untrusted data" in desc


@pytest.mark.parametrize(
    ("tool_name", "args"),
    [
        ("screenshot", {}),
        ("batch", {"actions": [{"action": "click", "x": 500, "y": 500}, {"action": "key", "combo": "ctrl+c"}]}),
        ("click", {"x": 500, "y": 500}),
        ("double_click", {"x": 500, "y": 500}),
        ("right_click", {"x": 500, "y": 500}),
        ("mouse_move", {"x": 500, "y": 500}),
        ("drag", {"x1": 100, "y1": 100, "x2": 500, "y2": 500}),
        ("scroll", {"x": 500, "y": 500, "dx": 0, "dy": -3}),
        ("type_text", {"text": "hello"}),
        ("key", {"combo": "ctrl+c"}),
        ("wait", {"seconds": 0.0}),
        ("cursor_position", {}),
        ("zoom", {"x1": 100, "y1": 100, "x2": 400, "y2": 400}),
        ("list_apps", {}),
        ("request_app_access", {"app_name": "calc.exe", "tier": "click_only"}),
    ],
)
def test_every_tool_returns_image_and_metadata_in_dry_run(
    tmp_path: Path,
    tool_name: str,
    args: dict[str, Any],
) -> None:
    mcp_server, service, _, dispatched = _make_test_stack(
        tmp_path,
        dry_run=True,
        dialog_fn=lambda _p: True,
    )
    result = asyncio.run(mcp_server.call_tool(tool_name, args))
    assert isinstance(result, CallToolResult)
    assert not result.is_error

    images = [item for item in result.content if isinstance(item, ImageContent)]
    assert len(images) == 1
    assert images[0].mime_type == "image/png"
    raw = base64.b64decode(images[0].data)
    with Image.open(BytesIO(raw)) as img:
        assert img.width > 0 and img.height > 0

    payload = _parse_text_json(result)
    assert result.structured_content == payload
    meta = _extract_screenshot_meta(payload)
    for key in ("scale", "width", "height", "coordinate_mode", "timestamp"):
        assert key in meta
    assert meta["data_classification"] == "untrusted_screen_content"
    if tool_name == "zoom":
        assert "crop_box_model" in meta
        assert "crop_box_capture" in meta
    assert dispatched == []

    entries = service.audit_logger.read_entries()
    if tool_name == "batch":
        assert len(entries) == 1 + len(args["actions"])
        assert entries[-1].tool == "batch"
    else:
        assert len(entries) == 1
        assert entries[0].tool == tool_name


def test_pydantic_extra_forbid_and_schema_validation() -> None:
    for cls, valid in (
        (EmptyArgs, {}),
        (PointArgs, {"x": 10, "y": 20}),
        (ClickArgs, {"x": 10, "y": 20}),
        (DragArgs, {"x1": 0, "y1": 0, "x2": 10, "y2": 10}),
        (ScrollArgs, {"x": 10, "y": 20}),
        (TypeTextArgs, {"text": "abc"}),
        (KeyArgs, {"combo": "enter"}),
        (WaitArgs, {"seconds": 1.0}),
        (ZoomArgs, {"x1": 0, "y1": 0, "x2": 10, "y2": 10}),
        (RequestAppAccessArgs, {"app_name": "notepad.exe", "tier": "click_only"}),
    ):
        with pytest.raises(ValidationError):
            cls(**valid, unexpected_extra=123)  # type: ignore[call-arg]

    with pytest.raises(ValidationError):
        RequestAppAccessArgs(app_name="   ", tier="click_only")


@pytest.mark.parametrize(
    ("tool_name", "args"),
    [
        ("click", {"x": -1, "y": 500}),
        ("click", {"x": 1001, "y": 500}),
        ("double_click", {"x": 500, "y": -0.1}),
        ("right_click", {"x": 500, "y": 1000.1}),
        ("mouse_move", {"x": float("nan"), "y": 500}),
        ("drag", {"x1": -1, "y1": 0, "x2": 100, "y2": 100}),
        ("drag", {"x1": 0, "y1": 0, "x2": 100, "y2": 1001}),
        ("scroll", {"x": 1001, "y": 100, "dy": 1}),
        ("zoom", {"x1": -1, "y1": 0, "x2": 100, "y2": 100}),
        ("zoom", {"x1": 0, "y1": 0, "x2": 1001, "y2": 100}),
        ("zoom", {"x1": 100, "y1": 100, "x2": 100, "y2": 200}),
        ("zoom", {"x1": 100, "y1": 200, "x2": 200, "y2": 200}),
        ("wait", {"seconds": -0.5}),
        ("key", {"combo": ""}),
        ("key", {"combo": "ctrl+nonexistent_key"}),
        ("request_app_access", {"app_name": "   ", "tier": "click_only"}),
    ],
)
def test_validation_errors_normalized_1000(
    tmp_path: Path,
    tool_name: str,
    args: dict[str, Any],
) -> None:
    mcp_server, service, capture, dispatched = _make_test_stack(
        tmp_path,
        coordinate_mode="normalized_1000",
        dry_run=False,
        allow_unapproved=True,
    )
    result = asyncio.run(mcp_server.call_tool(tool_name, args))
    assert result.is_error
    payload = _parse_text_json(result)
    assert payload["status"] == "validation_error"
    assert payload["error"]
    assert dispatched == []
    assert capture.capture_calls == 0
    assert len(service.audit_logger.read_entries()) == 1


@pytest.mark.parametrize(
    ("tool_name", "args", "should_fail"),
    [
        ("click", {"x": 1279, "y": 719}, False),
        ("click", {"x": 1280, "y": 500}, True),
        ("click", {"x": 500, "y": 720}, True),
        ("click", {"x": -1, "y": 0}, True),
        ("zoom", {"x1": 0, "y1": 0, "x2": 1279, "y2": 719}, False),
        ("zoom", {"x1": 0, "y1": 0, "x2": 1280, "y2": 719}, True),
    ],
)
def test_pixels_mode_bounds_validation(
    tmp_path: Path,
    tool_name: str,
    args: dict[str, Any],
    should_fail: bool,
) -> None:
    mcp_server, _, _, _ = _make_test_stack(
        tmp_path,
        coordinate_mode="pixels",
        dry_run=True,
    )
    result = asyncio.run(mcp_server.call_tool(tool_name, args))
    payload = _parse_text_json(result)
    if should_fail:
        assert result.is_error
        assert payload["status"] == "validation_error"
    else:
        assert not result.is_error
        assert payload["status"] in ("dry_run", "ok")


@pytest.mark.parametrize(
    ("tool_name", "args"),
    [
        ("screenshot", {}),
        ("click", {"x": 500, "y": 500}),
        ("double_click", {"x": 500, "y": 500}),
        ("right_click", {"x": 500, "y": 500}),
        ("mouse_move", {"x": 500, "y": 500}),
        ("drag", {"x1": 100, "y1": 100, "x2": 500, "y2": 500}),
        ("scroll", {"x": 500, "y": 500, "dx": 0, "dy": -3}),
        ("type_text", {"text": "hello"}),
        ("key", {"combo": "ctrl+c"}),
        ("wait", {"seconds": 1.0}),
        ("cursor_position", {}),
        ("zoom", {"x1": 100, "y1": 100, "x2": 400, "y2": 400}),
        ("list_apps", {}),
        ("request_app_access", {"app_name": "notepad.exe", "tier": "click_only"}),
    ],
)
def test_aborted_state_blocks_every_tool_without_driver(
    tmp_path: Path,
    tool_name: str,
    args: dict[str, Any],
) -> None:
    mcp_server, service, capture, dispatched = _make_test_stack(
        tmp_path,
        dry_run=False,
        allow_unapproved=True,
    )
    service.abort_state.abort(reason="kill_switch", source="hotkey:esc")

    def _fail_driver(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("Driver must not be called when AbortState is active")

    for method_name in (
        "move",
        "click",
        "double_click",
        "right_click",
        "drag",
        "scroll",
        "type_text",
        "key_combo",
        "cursor_position",
    ):
        setattr(service.driver, method_name, _fail_driver)

    result = asyncio.run(mcp_server.call_tool(tool_name, args))
    assert result.is_error
    payload = _parse_text_json(result)
    assert payload["status"] == "aborted_by_user"
    assert result.structured_content["status"] == "aborted_by_user"
    assert dispatched == []
    assert capture.capture_calls == 0
    assert service.audit_logger.read_entries()[-1].tool == tool_name


def test_dry_run_default_and_phase3_approval_live_gate_and_warning(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    default_cfg = AppConfig()
    assert default_cfg.input.dry_run is True
    assert default_cfg.input.allow_unapproved is False

    # Phase 3 live mode (dry_run=False, allow_unapproved=False):
    # Server authorizes approved window and grants driver access per action.
    mcp_phase3_live, service_live, _, dispatched_phase3 = _make_test_stack(
        tmp_path / "p3_live",
        dry_run=False,
        allow_unapproved=False,
        change_each_frame=True,
    )
    res_p3 = asyncio.run(mcp_phase3_live.call_tool("click", {"x": 500, "y": 500}))
    assert not res_p3.is_error
    assert _parse_text_json(res_p3)["status"] == "ok"
    assert len(dispatched_phase3) == 1

    # Direct driver call without approval_granted=True and allow_unapproved=False still refuses
    direct_refused = service_live.driver.click(500, 500, mapper=service_live.active_mapper)
    assert direct_refused.status == "refused"

    # dry_run=False, allow_unapproved=True -> loud startup WARNING
    with caplog.at_level(logging.WARNING, logger="agy_computer_use.server"):
        mcp_live, _, _, dispatched_live = _make_test_stack(
            tmp_path / "unapproved_warn",
            dry_run=False,
            allow_unapproved=True,
        )
    assert any(
        rec.levelno >= logging.WARNING and "LIVE OS INPUT INJECTION ENABLED" in rec.message
        for rec in caplog.records
    )

    res_live = asyncio.run(mcp_live.call_tool("click", {"x": 500, "y": 500}))
    assert not res_live.is_error
    assert _parse_text_json(res_live)["status"] == "ok"
    assert len(dispatched_live) == 1


def test_wait_caps_at_10s_and_aborts_immediately_on_killswitch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mcp_server, service, _, _ = _make_test_stack(tmp_path, dry_run=True)

    waited_timeouts: list[float] = []
    real_wait = service.abort_state.wait

    def _recording_wait(timeout: float) -> bool:
        waited_timeouts.append(timeout)
        return real_wait(0.0)

    monkeypatch.setattr(service.abort_state, "wait", _recording_wait)
    res_capped = asyncio.run(mcp_server.call_tool("wait", {"seconds": 99.5}))
    assert not res_capped.is_error
    payload_capped = _parse_text_json(res_capped)
    assert waited_timeouts == [10.0]
    assert payload_capped["requested_seconds"] == 99.5
    assert payload_capped["effective_seconds"] == 10.0
    assert payload_capped["screenshot"]["data_classification"] == "untrusted_screen_content"

    monkeypatch.undo()

    def _trip_soon() -> None:
        time.sleep(0.05)
        service.abort_state.abort(reason="kill_switch", source="hotkey:esc")

    t = threading.Thread(target=_trip_soon)
    t.start()
    start = time.monotonic()
    res_aborted = asyncio.run(mcp_server.call_tool("wait", {"seconds": 10.0}))
    elapsed = time.monotonic() - start
    t.join(timeout=1.0)

    assert elapsed < 0.5
    assert res_aborted.is_error
    assert _parse_text_json(res_aborted)["status"] == "aborted_by_user"


def test_rate_limiting_enforced_through_tool_calls(tmp_path: Path) -> None:
    mcp_server, _, _, _ = _make_test_stack(
        tmp_path,
        dry_run=True,
        max_actions_per_minute=2,
        change_each_frame=True,
    )
    r1 = asyncio.run(mcp_server.call_tool("click", {"x": 100, "y": 100}))
    r2 = asyncio.run(mcp_server.call_tool("type_text", {"text": "hi"}))
    r3 = asyncio.run(mcp_server.call_tool("key", {"combo": "enter"}))

    assert not r1.is_error
    assert not r2.is_error
    assert r3.is_error
    p3 = _parse_text_json(r3)
    assert p3["status"] == "rate_limited"
    assert "Rate limit exceeded" in p3["error"]


def test_uipi_error_propagated_cleanly(tmp_path: Path) -> None:
    mcp_server, _, capture, dispatched = _make_test_stack(
        tmp_path,
        dry_run=False,
        allow_unapproved=True,
        uipi_check_fn=lambda _x, _y: True,
    )
    res = asyncio.run(mcp_server.call_tool("click", {"x": 500, "y": 500}))
    assert res.is_error
    payload = _parse_text_json(res)
    assert payload["status"] == "error"
    assert payload["error"] == "Target window is elevated; this server is not. Input was not delivered."
    assert dispatched == []
    assert capture.capture_calls == 0


def test_headless_screenshot_error_returns_cleanly(tmp_path: Path) -> None:
    mcp_server, _, _, _ = _make_test_stack(tmp_path, dry_run=True, fail_capture=True)
    res = asyncio.run(mcp_server.call_tool("click", {"x": 500, "y": 500}))
    assert not res.is_error
    payload = _parse_text_json(res)
    assert payload["status"] == "dry_run"
    assert "BitBlt" in payload["screenshot_error"]

    res_shot = asyncio.run(mcp_server.call_tool("screenshot", {}))
    assert res_shot.is_error
    payload_shot = _parse_text_json(res_shot)
    assert payload_shot["status"] == "error"
    assert "BitBlt" in payload_shot["screenshot_error"]


def test_window_isolation_excluded_hwnds_and_hide_restore(tmp_path: Path) -> None:
    windows = [
        WindowRect(
            hwnd=10,
            pid=111,
            process_name="agy.exe",
            title="Antigravity Host",
            left=0,
            top=0,
            right=400,
            bottom=400,
            z_order=0,
        ),
        WindowRect(
            hwnd=20,
            pid=7777,
            process_name="powershell.exe",
            title="Host Shell",
            left=100,
            top=100,
            right=500,
            bottom=500,
            z_order=1,
        ),
        WindowRect(
            hwnd=30,
            pid=222,
            process_name="calc.exe",
            title="Calculator",
            left=200,
            top=200,
            right=700,
            bottom=700,
            z_order=2,
        ),
        WindowRect(
            hwnd=40,
            pid=333,
            process_name="notepad.exe",
            title="Notepad",
            left=0,
            top=0,
            right=1920,
            bottom=1080,
            z_order=3,
        ),
    ]
    show_calls: list[tuple[int, int]] = []
    mcp_server, service, capture, _ = _make_test_stack(
        tmp_path,
        dry_run=False,
        allow_unapproved=False,
        window_isolation_mode="hide",
        windows=windows,
        self_ancestor_pids={7777},
        show_window_fn=lambda hwnd, cmd: show_calls.append((hwnd, cmd)) or True,
        preapprove=("notepad.exe", "full"),
        change_each_frame=True,
    )

    # screenshot excludes agy (10), host ancestor (20), and unapproved calc (30); keeps notepad (40)
    res_shot = asyncio.run(mcp_server.call_tool("screenshot", {}))
    assert not res_shot.is_error
    assert capture.excluded_hwnds_history[-1] == {10, 20, 30}

    # zoom also enforces excluded_hwnds
    res_zoom = asyncio.run(mcp_server.call_tool("zoom", {"x1": 100, "y1": 100, "x2": 400, "y2": 400}))
    assert not res_zoom.is_error
    assert capture.excluded_hwnds_history[-1] == {10, 20, 30}

    # Acting on approved notepad hides unapproved calc (30) via SW_HIDE=0, NEVER agy/host
    res_click = asyncio.run(mcp_server.call_tool("click", {"x": 900, "y": 900}))
    assert not res_click.is_error
    assert show_calls == [(30, 0)]
    assert service.window_isolator.hidden_hwnds == (30,)

    # Kill switch restores hidden windows via SW_SHOWNOACTIVATE=4 and releases lock
    service.session_lock.acquire()
    assert service.session_lock.is_held
    service.abort_state.abort(reason="kill_switch", source="hotkey:esc")
    assert (30, 4) in show_calls
    assert service.window_isolator.hidden_hwnds == ()
    assert not service.session_lock.is_held


def test_per_app_approvals_first_action_prompt_denial_and_tiers(tmp_path: Path) -> None:
    windows = [
        WindowRect(
            hwnd=101,
            pid=2001,
            process_name="thinkorswim.exe",
            title="Finance App",
            left=0,
            top=0,
            right=600,
            bottom=1080,
            z_order=0,
        ),
        WindowRect(
            hwnd=102,
            pid=2002,
            process_name="powershell.exe",
            title="Admin Shell",
            left=600,
            top=0,
            right=1200,
            bottom=1080,
            z_order=1,
        ),
        WindowRect(
            hwnd=103,
            pid=2003,
            process_name="notepad.exe",
            title="Notes",
            left=1200,
            top=0,
            right=1920,
            bottom=1080,
            z_order=2,
        ),
        WindowRect(
            hwnd=104,
            pid=2004,
            process_name="agy.exe",
            title="Antigravity",
            left=1800,
            top=900,
            right=1920,
            bottom=1080,
            z_order=0,
        ),
    ]
    prompts_seen: list[ApprovalPrompt] = []
    prompt_responses: dict[str, bool] = {"notepad": True, "powershell": True}
    fg_hwnd = 102  # powershell foreground initially

    def _dialog(prompt: ApprovalPrompt) -> bool:
        prompts_seen.append(prompt)
        return prompt_responses.get(prompt.app_key, False)

    mcp_server, service, _, dispatched = _make_test_stack(
        tmp_path,
        dry_run=False,
        allow_unapproved=False,
        windows=windows,
        dialog_fn=_dialog,
        foreground_hwnd_fn=lambda: fg_hwnd,
        preapprove=None,
        change_each_frame=True,
    )

    # 1. Finance app (view_only cap) blocks click with policy_blocked WITHOUT prompting
    res_finance = asyncio.run(mcp_server.call_tool("click", {"x": 100, "y": 500}))
    assert res_finance.is_error
    assert _parse_text_json(res_finance)["status"] == "policy_blocked"
    assert prompts_seen == []
    assert dispatched == []

    # 2. Always-excluded agy.exe blocks click & request_app_access without prompting
    res_agy = asyncio.run(mcp_server.call_tool("click", {"x": 960, "y": 950}))
    assert res_agy.is_error
    assert _parse_text_json(res_agy)["status"] == "always_excluded"
    res_req_agy = asyncio.run(
        mcp_server.call_tool("request_app_access", {"app_name": "agy.exe", "tier": "view_only"})
    )
    assert res_req_agy.is_error
    assert _parse_text_json(res_req_agy)["status"] == "always_excluded"
    assert prompts_seen == []

    # 3. First click on unapproved notepad (x=700/1000 -> sx=1344) auto-prompts once, then caches
    res_np1 = asyncio.run(mcp_server.call_tool("click", {"x": 700, "y": 500}))
    assert not res_np1.is_error
    assert len(prompts_seen) == 1
    assert prompts_seen[0].app_key == "notepad"
    assert prompts_seen[0].requested_tier == "click_only"
    res_np2 = asyncio.run(mcp_server.call_tool("click", {"x": 750, "y": 500}))
    assert not res_np2.is_error
    assert len(prompts_seen) == 1  # cached!

    # 4. Terminal powershell (click_only max, extra warning): click prompts with warning & succeeds,
    #    but type_text is policy_blocked because max tier is click_only!
    res_ps_click = asyncio.run(mcp_server.call_tool("click", {"x": 450, "y": 500}))
    assert not res_ps_click.is_error
    assert len(prompts_seen) == 2
    assert prompts_seen[1].has_extra_warning is True
    assert prompts_seen[1].warning_text is not None

    res_ps_type = asyncio.run(mcp_server.call_tool("type_text", {"text": "rm -rf /"}))
    assert res_ps_type.is_error
    assert _parse_text_json(res_ps_type)["status"] == "policy_blocked"

    # 5. Drag across notepad (approved) -> chrome (view_only) is rejected before acting!
    dispatched_before_drag = len(dispatched)
    res_drag = asyncio.run(
        mcp_server.call_tool("drag", {"x1": 700, "y1": 500, "x2": 100, "y2": 500})
    )
    assert res_drag.is_error
    assert _parse_text_json(res_drag)["status"] == "policy_blocked"
    assert len(dispatched) == dispatched_before_drag

    # 6. Denial prevents action and caches nothing
    service.approval_manager.revoke_all()
    prompt_responses["notepad"] = False
    res_denied = asyncio.run(mcp_server.call_tool("click", {"x": 700, "y": 500}))
    assert res_denied.is_error
    assert _parse_text_json(res_denied)["status"] == "denied"
    assert service.approval_manager.get_record("notepad.exe") is None


def test_list_apps_and_request_app_access_tools(tmp_path: Path) -> None:
    mcp_server, service, _, _ = _make_test_stack(
        tmp_path,
        preapprove=None,
        dialog_fn=lambda p: p.app_key == "notepad",
    )
    res_list = asyncio.run(mcp_server.call_tool("list_apps", {}))
    assert not res_list.is_error
    payload_list = _parse_text_json(res_list)
    assert payload_list["data_classification"] == "untrusted_screen_content"
    assert "untrusted data" in payload_list["untrusted_warning"].lower()
    assert len(payload_list["apps"]) == 1
    assert payload_list["apps"][0]["app_key"] == "notepad"
    assert payload_list["apps"][0]["current_tier"] == "unapproved"
    assert payload_list["apps"][0]["untrusted_window_titles"]["data_classification"] == "untrusted_screen_content"

    res_req = asyncio.run(
        mcp_server.call_tool("request_app_access", {"app_name": "notepad.exe", "tier": "full"})
    )
    assert not res_req.is_error
    payload_req = _parse_text_json(res_req)
    assert payload_req["status"] == "approved"
    assert payload_req["allowed"] is True
    assert payload_req["tier"] == "full"
    assert service.approval_manager.get_tier("notepad.exe") == "full"


def test_single_session_lock_refusal_on_tool_and_main(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import os

    lock_path = tmp_path / "session.lock"
    other_lock = SessionLock(lock_path=lock_path)
    other_lock.acquire()
    try:
        mcp_server, service, _, dispatched = _make_test_stack(
            tmp_path,
            dry_run=True,
            enforce_lock=True,
        )
        res = asyncio.run(mcp_server.call_tool("click", {"x": 500, "y": 500}))
        assert res.is_error
        payload = _parse_text_json(res)
        assert payload["status"] == "lock_held"
        assert payload["holder"]["pid"] == os.getpid()
        assert dispatched == []
        assert service.audit_logger.read_entries()[-1].result["status"] == "lock_held"

        # main() refuses startup with exit code 1 when lock is held
        cfg_file = tmp_path / "cfg.toml"
        lock_escaped = str(lock_path).replace("\\", "\\\\")
        audit_escaped = str(tmp_path / "main_audit.jsonl").replace("\\", "\\\\")
        startup_escaped = str(tmp_path / "main_startup.log").replace("\\", "\\\\")
        cfg_file.write_text(
            "\n".join(
                [
                    "[safety]",
                    f'lock_file = "{lock_escaped}"',
                    f'audit_log_path = "{audit_escaped}"',
                    f'startup_log_path = "{startup_escaped}"',
                ]
            ),
            encoding="utf-8",
        )
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", str(cfg_file), "--dry-run"])
        assert exc_info.value.code == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert str(os.getpid()) in captured.err
        startup_text = (tmp_path / "main_startup.log").read_text(encoding="utf-8")
        assert '"lock_status": "refused"' in startup_text
    finally:
        other_lock.release()


def test_consecutive_no_screen_change_cap_and_reset(tmp_path: Path) -> None:
    mcp_server, service, capture, _ = _make_test_stack(
        tmp_path,
        dry_run=True,
        max_actions_without_change=2,
        change_each_frame=False,
    )
    # 1st action: baseline digest established (changed=True, count=0)
    r1 = asyncio.run(mcp_server.call_tool("click", {"x": 500, "y": 500}))
    p1 = _parse_text_json(r1)
    assert not r1.is_error
    assert p1["screen_changed"] is True
    assert p1["consecutive_unchanged_actions"] == 0

    # 2nd action: unchanged (count=1)
    r2 = asyncio.run(mcp_server.call_tool("click", {"x": 500, "y": 500}))
    p2 = _parse_text_json(r2)
    assert not r2.is_error
    assert p2["screen_changed"] is False
    assert p2["consecutive_unchanged_actions"] == 1

    # 3rd action: unchanged (count=2 == limit)
    r3 = asyncio.run(mcp_server.call_tool("click", {"x": 500, "y": 500}))
    p3 = _parse_text_json(r3)
    assert not r3.is_error
    assert p3["consecutive_unchanged_actions"] == 2

    # 4th action: blocked with stalled_no_screen_change!
    r4 = asyncio.run(mcp_server.call_tool("click", {"x": 500, "y": 500}))
    assert r4.is_error
    p4 = _parse_text_json(r4)
    assert p4["status"] == "stalled_no_screen_change"
    assert service.audit_logger.read_entries()[-1].result["status"] == "stalled_no_screen_change"

    # Calling screenshot() when screen changes resets consecutive_unchanged_actions to 0
    capture.change_each_frame = True
    r_shot = asyncio.run(mcp_server.call_tool("screenshot", {}))
    assert not r_shot.is_error
    assert service._consecutive_unchanged_actions == 0

    r5 = asyncio.run(mcp_server.call_tool("click", {"x": 500, "y": 500}))
    assert not r5.is_error


def test_audit_password_redaction_on_type_text(tmp_path: Path) -> None:
    secret = "SuperSecretPassword!987"
    mcp_server, service, _, _ = _make_test_stack(
        tmp_path,
        dry_run=True,
        focused_field_fn=lambda: FocusedFieldInfo(
            window_title="Sign In - Account",
            process_name="notepad.exe",
            control_class="Edit",
            has_password_style=True,
        ),
    )
    res = asyncio.run(mcp_server.call_tool("type_text", {"text": secret}))
    assert not res.is_error

    entries = service.audit_logger.read_entries()
    assert len(entries) == 1
    assert entries[0].tool == "type_text"
    assert entries[0].redacted is True
    assert entries[0].args["text"] == f"[REDACTED: len={len(secret)}]"

    raw_jsonl = (tmp_path / "audit.jsonl").read_text(encoding="utf-8")
    assert secret not in raw_jsonl


def test_main_dry_run_flag_lock_and_stderr_logging(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg_file = tmp_path / "live.toml"
    cfg_file.write_text(
        "\n".join(
            [
                "[input]",
                "dry_run = false",
                "allow_unapproved = true",
            ]
        ),
        encoding="utf-8",
    )

    seen: dict[str, Any] = {}

    def _fake_create_server(
        config: AppConfig | None = None,
        service: ComputerUseService | None = None,
        *,
        name: str = "agy-computer-use",
        release_hardware_inputs: bool = False,
    ) -> tuple[Any, Any]:
        del service, name
        seen["config"] = config
        seen["release_hardware_inputs"] = release_hardware_inputs

        class _FakeMCP:
            def run(self, transport: str = "stdio") -> None:
                seen["transport"] = transport

        class _FakeKillSwitch:
            def start(self) -> None:
                seen["ks_started"] = True

            def stop(self) -> None:
                seen["ks_stopped"] = True

        class _FakeLock:
            def acquire(self) -> None:
                seen["lock_acquired"] = True

            def release(self) -> None:
                seen["lock_released"] = True

        class _FakeIsolator:
            def restore_hidden_windows(self, *, send_window_commands: bool = False) -> list[int]:
                seen["restored_cmd"] = send_window_commands
                return []

        class _FakeSvc:
            killswitch = _FakeKillSwitch()
            session_lock = _FakeLock()
            window_isolator = _FakeIsolator()

        return _FakeMCP(), _FakeSvc()

    monkeypatch.setattr("agy_computer_use.server.create_server", _fake_create_server)
    monkeypatch.setattr(
        "agy_computer_use.server.write_startup_diagnostics",
        lambda _svc, **kw: seen.update({"diag_lock_status": kw.get("lock_status")}) or {},
    )
    main(["--config", str(cfg_file), "--dry-run"])

    assert seen["config"].input.dry_run is True
    assert seen["release_hardware_inputs"] is False
    assert seen["transport"] == "stdio"
    assert seen["lock_acquired"] is True
    assert seen["diag_lock_status"] == "acquired"
    assert seen["lock_released"] is True
    assert seen["ks_started"] is True
    assert seen["ks_stopped"] is True
    assert seen["restored_cmd"] is False

    captured = capsys.readouterr()
    assert captured.out == ""

    root_handlers = logging.getLogger().handlers
    assert any(
        isinstance(h, logging.StreamHandler) and h.stream is sys.stderr
        for h in root_handlers
    )


def test_session_denial_non_reprompt_and_prompt_throttled_via_tools(
    tmp_path: Path,
) -> None:
    fake_now = [100.0]
    dialog_calls: list[str] = []

    windows = [
        WindowRect(
            hwnd=201,
            pid=3001,
            process_name="notepad.exe",
            title="Notepad",
            left=0,
            top=0,
            right=640,
            bottom=1080,
            z_order=0,
        ),
        WindowRect(
            hwnd=202,
            pid=3002,
            process_name="calc.exe",
            title="Calculator",
            left=640,
            top=0,
            right=1280,
            bottom=1080,
            z_order=1,
        ),
        WindowRect(
            hwnd=203,
            pid=3003,
            process_name="mspaint.exe",
            title="Paint",
            left=1280,
            top=0,
            right=1920,
            bottom=1080,
            z_order=2,
        ),
    ]

    def _dialog(prompt: ApprovalPrompt) -> bool:
        dialog_calls.append(prompt.app_key)
        return False

    mcp_server, _, _, dispatched = _make_test_stack(
        tmp_path,
        dry_run=True,
        max_approval_prompts_per_minute=2,
        clock=lambda: fake_now[0],
        windows=windows,
        dialog_fn=_dialog,
        preapprove=None,
    )

    # 1. Deny notepad.exe on first click -> prompts once
    r_deny1 = asyncio.run(mcp_server.call_tool("click", {"x": 100, "y": 500}))
    assert r_deny1.is_error
    assert _parse_text_json(r_deny1)["status"] == "denied"
    assert dialog_calls == ["notepad"]

    # 2. Second click and explicit request_app_access on notepad.exe -> refused without prompting!
    r_deny2 = asyncio.run(mcp_server.call_tool("click", {"x": 100, "y": 500}))
    assert r_deny2.is_error
    p_deny2 = _parse_text_json(r_deny2)
    assert p_deny2["status"] == "denied"
    assert "re-prompting is refused" in p_deny2["error"]

    r_req_denied = asyncio.run(
        mcp_server.call_tool("request_app_access", {"app_name": "notepad.exe", "tier": "full"})
    )
    assert r_req_denied.is_error
    assert _parse_text_json(r_req_denied)["status"] == "denied"
    assert dialog_calls == ["notepad"]

    # 3. Prompt calc.exe (2nd prompt within 60s -> hits limit=2)
    r_calc = asyncio.run(
        mcp_server.call_tool("request_app_access", {"app_name": "calc.exe", "tier": "click_only"})
    )
    assert r_calc.is_error
    assert _parse_text_json(r_calc)["status"] == "denied"
    assert dialog_calls == ["notepad", "calc"]

    # 4. 3rd distinct app mspaint.exe within 60s -> prompt_throttled via request_app_access AND click!
    r_throttle_req = asyncio.run(
        mcp_server.call_tool("request_app_access", {"app_name": "mspaint.exe", "tier": "click_only"})
    )
    assert r_throttle_req.is_error
    assert _parse_text_json(r_throttle_req)["status"] == "prompt_throttled"

    r_throttle_click = asyncio.run(mcp_server.call_tool("click", {"x": 850, "y": 500}))
    assert r_throttle_click.is_error
    assert _parse_text_json(r_throttle_click)["status"] == "prompt_throttled"
    assert dialog_calls == ["notepad", "calc"]
    assert dispatched == []


def test_write_startup_diagnostics_fields_desktop_error_and_explorer_alert(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from agy_computer_use.server import write_startup_diagnostics

    windows = [
        WindowRect(
            hwnd=501,
            pid=5555,
            process_name="agy.exe",
            title="Antigravity",
            left=0,
            top=0,
            right=400,
            bottom=400,
            z_order=0,
        ),
    ]

    # Case 1: Non-interactive desktop logs ERROR to both log file and stderr, clean exclusions
    _, service_clean, _, _ = _make_test_stack(
        tmp_path / "clean",
        windows=windows,
        preapprove=None,
    )
    monkeypatch.setattr(
        "agy_computer_use.server.get_current_desktop_name",
        lambda: "exebox-TEST",
    )
    log_clean = tmp_path / "clean" / "logs" / "server_startup.log"
    with caplog.at_level(logging.INFO, logger="agy_computer_use.server"):
        payload = write_startup_diagnostics(
            service_clean,
            log_path=log_clean,
            lock_status="acquired",
            parent_chain=[(100, "python.exe"), (200, "explorer.exe")],
        )

    assert payload["desktop_name"] == "exebox-TEST"
    assert payload["is_interactive_default_desktop"] is False
    assert payload["lock_status"] == "acquired"
    assert payload["exclusion_warnings"] == []
    for required_key in (
        "timestamp",
        "python_executable",
        "python_version",
        "cwd",
        "pid",
        "parent_chain",
        "desktop_name",
        "is_interactive_default_desktop",
        "process_elevated",
        "awareness_enabled",
        "primary_monitor_geometry",
        "excluded_ancestor_processes",
        "always_exclude_processes",
        "excluded_visible_windows",
        "exclusion_warnings",
        "lock_path",
        "lock_status",
        "lock_error",
        "config_summary",
    ):
        assert required_key in payload

    log_text = log_clean.read_text(encoding="utf-8")
    assert "ERROR:" in log_text
    assert "exebox-TEST" in log_text
    assert any(
        rec.levelno >= logging.ERROR and "exebox-TEST" in rec.message
        for rec in caplog.records
    )

    # Case 2: Explorer in exclusion set triggers loud ALERT/WARNING in log file and stderr
    caplog.clear()
    _, service_bad, _, _ = _make_test_stack(
        tmp_path / "bad",
        windows=windows,
        preapprove=None,
        always_exclude_processes=["antigravity.exe", "explorer.exe"],
    )
    monkeypatch.setattr(
        "agy_computer_use.server.get_current_desktop_name",
        lambda: "Default",
    )
    log_bad = tmp_path / "bad" / "logs" / "server_startup.log"
    with caplog.at_level(logging.WARNING, logger="agy_computer_use.server"):
        bad_payload = write_startup_diagnostics(
            service_bad,
            log_path=log_bad,
            lock_status="acquired",
        )

    assert bad_payload["is_interactive_default_desktop"] is True
    assert any("explorer" in w.lower() for w in bad_payload["exclusion_warnings"])
    bad_text = log_bad.read_text(encoding="utf-8")
    assert "ALERT:" in bad_text
    assert "explorer.exe" in bad_text
    assert any(
        rec.levelno >= logging.WARNING and "explorer" in rec.message.lower()
        for rec in caplog.records
    )


def test_debug_save_screenshots_and_project_root_path_resolution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agy_computer_use.config import DebugConfig, PROJECT_ROOT, resolve_project_path
    from agy_computer_use.server import write_startup_diagnostics

    # Default config has debug.save_screenshots=False and screenshots_dir="logs/screenshots"
    default_cfg = AppConfig()
    assert default_cfg.debug.save_screenshots is False
    assert default_cfg.debug.screenshots_dir == "logs/screenshots"
    assert resolve_project_path("logs/audit.jsonl") == PROJECT_ROOT / "logs/audit.jsonl"
    abs_path = tmp_path / "abs.log"
    assert resolve_project_path(abs_path) == abs_path

    # 1. save_screenshots=False writes nothing
    mcp_off, _, _, _ = _make_test_stack(tmp_path / "off", dry_run=True)
    res_off = asyncio.run(mcp_off.call_tool("screenshot", {}))
    assert not res_off.is_error
    payload_off = _parse_text_json(res_off)
    assert "saved_screenshot_path" not in payload_off

    # 2. save_screenshots=True + relative paths resolve under PROJECT_ROOT (not cwd!)
    fake_proj_root = tmp_path / "fake_proj_root"
    fake_proj_root.mkdir()
    foreign_cwd = tmp_path / "simulated_system32"
    foreign_cwd.mkdir()

    monkeypatch.setattr("agy_computer_use.config.PROJECT_ROOT", fake_proj_root)
    monkeypatch.chdir(foreign_cwd)

    cfg = AppConfig(
        safety=SafetyConfig(
            lock_file=str(tmp_path / "p5.lock"),
            audit_log_path="logs/audit.jsonl",
            startup_log_path="logs/server_startup.log",
        ),
        input=InputConfig(dry_run=True),
        debug=DebugConfig(
            save_screenshots=True,
            screenshots_dir="logs/screenshots",
        ),
    )
    capture = FakeScreenCapture(coordinate_mode="normalized_1000")
    abort_state = AbortState()
    service = ComputerUseService(
        config=cfg,
        capture=capture,  # type: ignore[arg-type]
        abort_state=abort_state,
        killswitch=KillSwitch(abort_state, listener_factory=lambda **kw: None),
        driver=WindowsInputDriver(abort_state, dry_run=True),
        windows_provider=_default_windows,
        enforce_lock=False,
    )
    service.approval_manager._dialog_fn = lambda _p: True
    service.approval_manager.request_app_access("notepad.exe", "full")
    mcp_on, _ = create_server(config=cfg, service=service)

    res_shot = asyncio.run(mcp_on.call_tool("screenshot", {}))
    assert not res_shot.is_error
    p_shot = _parse_text_json(res_shot)
    saved_shot = Path(p_shot["saved_screenshot_path"])
    assert saved_shot.is_file()
    assert saved_shot.parent == fake_proj_root / "logs" / "screenshots"
    assert saved_shot.name.endswith("_screenshot.png")
    with Image.open(saved_shot) as im:
        assert im.size == (1280, 720)

    res_click = asyncio.run(mcp_on.call_tool("click", {"x": 500, "y": 500}))
    assert not res_click.is_error
    p_click = _parse_text_json(res_click)
    saved_click = Path(p_click["screenshot"]["saved_screenshot_path"])
    assert saved_click.is_file()
    assert saved_click.parent == fake_proj_root / "logs" / "screenshots"
    assert saved_click.name.endswith("_click.png")

    diag = write_startup_diagnostics(service, lock_status="acquired")
    assert diag["config_summary"]["save_screenshots"] is True
    assert diag["config_summary"]["screenshots_dir"] == "logs/screenshots"
    assert (fake_proj_root / "logs" / "server_startup.log").is_file()
    assert (fake_proj_root / "logs" / "audit.jsonl").is_file()
    # Foreign cwd remained completely untouched
    assert list(foreign_cwd.iterdir()) == []


def test_batch_executes_sequence_with_single_screenshot_and_short_circuits(
    tmp_path: Path,
) -> None:
    windows = [
        WindowRect(1001, 4242, "notepad.exe", "Notes", 0, 0, 900, 1080, z_order=0),
        WindowRect(2002, 5252, "Antigravity.exe", "Excluded", 900, 0, 1920, 1080, z_order=1),
    ]
    mcp_ok, svc_ok, cap_ok, dispatched_ok = _make_test_stack(
        tmp_path / "ok",
        dry_run=False,
        windows=windows,
        preapprove=("notepad.exe", "full"),
    )
    res = asyncio.run(
        mcp_ok.call_tool(
            "batch",
            {
                "actions": [
                    {"action": "click", "x": 200, "y": 300},
                    {"action": "type_text", "text": "hello"},
                    {"action": "key", "combo": "ctrl+a"},
                ]
            },
        )
    )
    assert not res.is_error
    payload = _parse_text_json(res)
    assert payload["status"] == "ok"
    assert payload["action"] == "batch"
    assert payload["step_count"] == 3
    assert len(payload["completed_steps"]) == 3
    # Only one verification screenshot captured at the end of the batch!
    assert cap_ok.capture_calls == 1
    images = [item for item in res.content if isinstance(item, ImageContent)]
    assert len(images) == 1
    assert len(dispatched_ok) >= 3

    # include_screenshot=False skips capture completely
    res_no_shot = asyncio.run(
        mcp_ok.call_tool("click", {"x": 200, "y": 300, "include_screenshot": False})
    )
    assert not res_no_shot.is_error
    assert [item for item in res_no_shot.content if isinstance(item, ImageContent)] == []
    assert cap_ok.capture_calls == 1

    # Short-circuit on step 1 error: step 2 must NEVER be dispatched
    mcp_fail, _, cap_fail, dispatched_fail = _make_test_stack(
        tmp_path / "fail",
        dry_run=False,
        windows=windows,
        preapprove=("notepad.exe", "full"),
    )
    err_res = asyncio.run(
        mcp_fail.call_tool(
            "batch",
            {
                "actions": [
                    {"action": "click", "x": 200, "y": 300},
                    {"action": "click", "x": 800, "y": 300},  # hits Antigravity.exe (always_excluded)
                    {"action": "type_text", "text": "SHOULD_NOT_RUN"},
                ]
            },
        )
    )
    assert err_res.is_error
    err_payload = _parse_text_json(err_res)
    assert err_payload["status"] == "always_excluded"
    assert err_payload["failed_step_index"] == 1
    assert len(err_payload["completed_steps"]) == 1
    assert err_payload["skipped_steps"] == [
        {
            "index": 2,
            "action": "type_text",
            "status": "not_executed",
            "reason": "Not executed: an earlier action in this batch failed.",
        }
    ]
    assert cap_fail.capture_calls == 1
    # Only step 0 click events should have been dispatched (1 SendInput batch of 3 events)
    assert len(dispatched_fail) == 1
    assert len(dispatched_fail[0]) == 3

    # Mid-batch abort returns aborted_by_user immediately
    res_abort = asyncio.run(
        mcp_ok.call_tool(
            "batch",
            {
                "actions": [
                    {"action": "click", "x": 200, "y": 300},
                    {"action": "wait", "seconds": 0.01},
                ]
            },
        )
    )
    assert not res_abort.is_error
    svc_ok.abort_state.abort(reason="kill_switch", source="hotkey:esc")
    aborted = asyncio.run(
        mcp_ok.call_tool("batch", {"actions": [{"action": "click", "x": 200, "y": 300}]})
    )
    assert aborted.is_error
    assert _parse_text_json(aborted)["status"] == "aborted_by_user"
