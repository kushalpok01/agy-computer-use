"""End-to-end MCP verification & latency benchmarks for native bin/agy-computer-use.exe."""

from __future__ import annotations

import asyncio
import base64
from contextlib import contextmanager
import ctypes
import io
import json
from pathlib import Path
import statistics
import subprocess
import sys
import time
from typing import Any, Iterator

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image
import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
NATIVE_EXE = REPO_ROOT / "bin" / "agy-computer-use.exe"

EXPECTED_17_TOOLS = {
    "screenshot",
    "batch",
    "draw_strokes",
    "launch_app",
    "click",
    "double_click",
    "right_click",
    "mouse_move",
    "drag",
    "scroll",
    "type_text",
    "key",
    "wait",
    "cursor_position",
    "zoom",
    "list_apps",
    "request_app_access",
}


def _current_desktop_name() -> str:
    if sys.platform != "win32":
        return "Default"
    u32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    hdesk = u32.GetThreadDesktop(k32.GetCurrentThreadId())
    buf = ctypes.create_unicode_buffer(256)
    u32.GetUserObjectInformationW(hdesk, 2, buf, ctypes.sizeof(buf), None)
    return buf.value or ""


def _is_interactive_default_desktop() -> bool:
    return _current_desktop_name().lower() == "default"


def _toml_path(p: Path) -> str:
    return str(p.resolve()).replace("\\", "\\\\")


def _write_test_config(
    tmp_path: Path,
    *,
    name: str = "config.toml",
    dry_run: bool = True,
    allow_unapproved: bool = False,
    auto_prompt: bool = False,
    lock_file: Path | None = None,
    audit_log: Path | None = None,
    startup_log: Path | None = None,
) -> tuple[Path, Path, Path, Path]:
    lock_p = lock_file or (tmp_path / f"{name}.lock")
    audit_p = audit_log or (tmp_path / f"{name}.audit.jsonl")
    startup_p = startup_log or (tmp_path / f"{name}.startup.log")
    cfg_p = tmp_path / name
    cfg_p.write_text(
        f"""[capture]
max_long_edge = 1280
coordinate_mode = "normalized_1000"
image_format = "JPEG"
jpeg_quality = 80
monitor_index = 0
always_exclude_processes = ["antigravity.exe", "agy.exe"]

[safety]
killswitch_key = "esc"
killswitch_secondary_combo = "ctrl+shift+q"
max_actions_per_minute = 90
max_approval_prompts_per_minute = 6
max_actions_without_change = 50
window_isolation_mode = "mask"
lock_file = "{_toml_path(lock_p)}"
lock_heartbeat_seconds = 3.0
lock_stale_seconds = 15.0
auto_prompt_on_first_action = {"true" if auto_prompt else "false"}
abort_reset_token_file = ""
audit_log_path = "{_toml_path(audit_p)}"
startup_log_path = "{_toml_path(startup_p)}"

[input]
driver = "auto"
dry_run = {"true" if dry_run else "false"}
allow_unapproved = {"true" if allow_unapproved else "false"}
move_duration = 0.0
drag_duration = 0.05
drag_steps = 5
type_chunk_size = 8
type_chunk_delay = 0.0
post_action_delay = 0.0
batch_step_delay = 0.0

[debug]
save_screenshots = false
screenshots_dir = "{_toml_path(tmp_path / 'screenshots')}"
""",
        encoding="utf-8",
    )
    return cfg_p, lock_p, audit_p, startup_p


def _is_error(result: Any) -> bool:
    if hasattr(result, "is_error"):
        return bool(result.is_error)
    return bool(getattr(result, "isError", False))


def _parse_startup_log(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    idx = text.find("{")
    assert idx != -1, f"No JSON object found in startup log {path}: {text!r}"
    return json.loads(text[idx:])


def _parse_tool_result(result: Any) -> tuple[dict[str, Any], bytes | None, str | None]:
    payload: dict[str, Any] = {}
    img_bytes: bytes | None = None
    mime_type: str | None = None
    for item in result.content:
        if getattr(item, "type", None) == "text":
            payload = json.loads(item.text)
        elif getattr(item, "type", None) == "image":
            img_bytes = base64.b64decode(item.data)
            mime_type = getattr(item, "mimeType", None)
    return payload, img_bytes, mime_type


@contextmanager
def _dummy_visible_window() -> Iterator[None]:
    """Spawn a sibling process with a large visible Win32 window (works on both Default and exebox desktops)."""
    helper_code = (
        "import ctypes, sys, time\n"
        "u32 = ctypes.windll.user32\n"
        "WS_OVERLAPPEDWINDOW = 0x00CF0000\n"
        "WS_VISIBLE = 0x10000000\n"
        "hwnd = u32.CreateWindowExW(0, 'STATIC', 'AGYTestCanvas', "
        "WS_OVERLAPPEDWINDOW | WS_VISIBLE, 100, 100, 1200, 800, 0, 0, 0, 0)\n"
        "u32.ShowWindow(hwnd, 5)\n"
        "u32.SetWindowPos(hwnd, -1, 100, 100, 1200, 800, 0x0040)\n"
        "print('READY', flush=True)\n"
        "time.sleep(30)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", helper_code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline().strip()
        assert line == "READY", f"Dummy window failed to start: {line!r}"
        time.sleep(0.1)
        yield
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.mark.skipif(not NATIVE_EXE.is_file(), reason="Native binary bin/agy-computer-use.exe not built")
def test_native_mcp_live_tools_and_latency_benchmarks(tmp_path: Path) -> None:
    """Verify cold start, all 16 tools, live screenshot/zoom/cursor/list_apps, and report exact ms."""
    cfg_p, _lock_p, audit_p, startup_p = _write_test_config(
        tmp_path,
        name="live_read.toml",
        dry_run=True,
        allow_unapproved=False,
        auto_prompt=False,
    )
    desktop = _current_desktop_name()
    interactive = _is_interactive_default_desktop()

    async def _run() -> dict[str, Any]:
        params = StdioServerParameters(
            command=str(NATIVE_EXE),
            args=["--config", str(cfg_p), "--dry-run"],
            cwd=str(REPO_ROOT),
        )
        t0 = time.perf_counter()
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools_resp = await session.list_tools()
                cold_start_ms = (time.perf_counter() - t0) * 1000.0

                tool_names = {t.name for t in tools_resp.tools}
                assert tool_names == EXPECTED_17_TOOLS, (
                    f"Missing={EXPECTED_17_TOOLS - tool_names}, Extra={tool_names - EXPECTED_17_TOOLS}"
                )

                # list_apps (works on both Default and sandbox desktops)
                t_a = time.perf_counter()
                a_res = await session.call_tool("list_apps", {})
                list_apps_ms = (time.perf_counter() - t_a) * 1000.0
                assert not _is_error(a_res)
                a_payload, _, _ = _parse_tool_result(a_res)
                assert a_payload["data_classification"] == "untrusted_screen_content"
                assert isinstance(a_payload.get("apps"), list)

                if interactive:
                    # First screenshot (cold capture)
                    t_s0 = time.perf_counter()
                    s0_res = await session.call_tool("screenshot", {})
                    first_ss_ms = (time.perf_counter() - t_s0) * 1000.0
                    assert not _is_error(s0_res)
                    s0_payload, s0_bytes, s0_mime = _parse_tool_result(s0_res)
                    assert s0_payload["data_classification"] == "untrusted_screen_content"
                    assert s0_mime == "image/jpeg"
                    assert s0_bytes is not None
                    with Image.open(io.BytesIO(s0_bytes)) as img:
                        assert img.format == "JPEG"
                        assert img.width > 0 and img.height > 0

                    # 3 warm screenshot calls
                    warm_ss_ms: list[float] = []
                    for _ in range(3):
                        ts = time.perf_counter()
                        res = await session.call_tool("screenshot", {})
                        warm_ss_ms.append((time.perf_counter() - ts) * 1000.0)
                        assert not _is_error(res)
                        p, b, m = _parse_tool_result(res)
                        assert p["data_classification"] == "untrusted_screen_content"
                        assert m == "image/jpeg" and b is not None
                        with Image.open(io.BytesIO(b)) as img:
                            assert img.format == "JPEG"

                    # zoom
                    t_z = time.perf_counter()
                    z_res = await session.call_tool(
                        "zoom", {"x1": 100, "y1": 100, "x2": 400, "y2": 400}
                    )
                    zoom_ms = (time.perf_counter() - t_z) * 1000.0
                    assert not _is_error(z_res)
                    z_payload, z_bytes, z_mime = _parse_tool_result(z_res)
                    assert z_payload["data_classification"] == "untrusted_screen_content"
                    assert z_mime == "image/jpeg" and z_bytes is not None
                    with Image.open(io.BytesIO(z_bytes)) as img:
                        assert img.format == "JPEG"
                        assert img.width > 0 and img.height > 0

                    # cursor_position
                    t_c = time.perf_counter()
                    c_res = await session.call_tool("cursor_position", {})
                    cursor_ms = (time.perf_counter() - t_c) * 1000.0
                    assert not _is_error(c_res)
                    c_payload, c_bytes, _ = _parse_tool_result(c_res)
                    assert c_payload["data_classification"] == "untrusted_screen_content"
                    assert "cursor" in c_payload
                    assert c_bytes is not None

                    return {
                        "interactive": True,
                        "cold_start_ms": cold_start_ms,
                        "first_screenshot_ms": first_ss_ms,
                        "warm_screenshot_ms": warm_ss_ms,
                        "warm_screenshot_median_ms": statistics.median(warm_ss_ms),
                        "warm_screenshot_mean_ms": statistics.mean(warm_ss_ms),
                        "zoom_ms": zoom_ms,
                        "cursor_position_ms": cursor_ms,
                        "list_apps_ms": list_apps_ms,
                        "tool_count": len(tool_names),
                    }

                # Non-interactive sandbox desktop (e.g. exebox-...): BitBlt fails cleanly without crashing.
                s0_res = await session.call_tool("screenshot", {})
                assert _is_error(s0_res)
                s0_payload, _, _ = _parse_tool_result(s0_res)
                assert "bitblt" in json.dumps(s0_payload).lower()

                z_res = await session.call_tool(
                    "zoom", {"x1": 100, "y1": 100, "x2": 400, "y2": 400}
                )
                assert _is_error(z_res)

                return {
                    "interactive": False,
                    "desktop": desktop,
                    "cold_start_ms": cold_start_ms,
                    "list_apps_ms": list_apps_ms,
                    "tool_count": len(tool_names),
                }

    metrics = asyncio.run(_run())

    # Verify startup log has exclusion_warnings == [] and lock_status == "acquired"
    assert startup_p.is_file(), f"Missing startup log at {startup_p}"
    startup_data = _parse_startup_log(startup_p)
    assert startup_data["lock_status"] == "acquired"
    assert startup_data["exclusion_warnings"] == []

    # Verify audit log exists and recorded calls
    assert audit_p.is_file(), f"Missing audit log at {audit_p}"
    audit_text = audit_p.read_text(encoding="utf-8")
    if interactive:
        assert "[BASE64_IMAGE_STRIPPED:" in audit_text
        print(
            "\n[BENCHMARK] Native C++20 agy-computer-use.exe (Interactive Default Desktop):\n"
            f"  cold_start (spawn+init+list_tools): {metrics['cold_start_ms']:.2f} ms ({metrics['tool_count']} tools)\n"
            f"  first_screenshot:                   {metrics['first_screenshot_ms']:.2f} ms\n"
            f"  warm_screenshot (3 runs):           {[round(x, 2) for x in metrics['warm_screenshot_ms']]} ms\n"
            f"    median={metrics['warm_screenshot_median_ms']:.2f} ms, mean={metrics['warm_screenshot_mean_ms']:.2f} ms\n"
            f"  zoom:                               {metrics['zoom_ms']:.2f} ms\n"
            f"  cursor_position:                    {metrics['cursor_position_ms']:.2f} ms\n"
            f"  list_apps:                          {metrics['list_apps_ms']:.2f} ms"
        )
    else:
        print(
            f"\n[BENCHMARK] Native C++20 agy-computer-use.exe (Non-interactive desktop={desktop!r}):\n"
            f"  cold_start (spawn+init+list_tools): {metrics['cold_start_ms']:.2f} ms ({metrics['tool_count']} tools)\n"
            f"  list_apps:                          {metrics['list_apps_ms']:.2f} ms\n"
            "  note: BitBlt screenshot/zoom require interactive 'Default' desktop (verified clean failure)."
        )


@pytest.mark.skipif(not NATIVE_EXE.is_file(), reason="Native binary bin/agy-computer-use.exe not built")
def test_native_mcp_draw_strokes_and_audit_redaction(tmp_path: Path) -> None:
    """Verify draw_strokes (smooth splines, pre_clicks, single-point fill, point formats, validation) & audit redaction."""
    cfg_p, _lock_p, audit_p, _startup_p = _write_test_config(
        tmp_path,
        name="draw_approved.toml",
        dry_run=True,
        allow_unapproved=True,
        auto_prompt=False,
    )

    async def _run() -> dict[str, Any]:
        params = StdioServerParameters(
            command=str(NATIVE_EXE),
            args=["--config", str(cfg_p), "--dry-run"],
            cwd=str(REPO_ROOT),
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                # Points sit squarely inside the 1200x800 dummy window at (100,100)-(1300,900)
                # (~52..677 x, ~92..833 y in 0-1000 normalized coords on 1920x1080).
                strokes_args = {
                    "strokes": [
                        {
                            "pre_clicks": [[200, 200], {"x": 220, "y": 200}],
                            "points": [
                                [200, 300],
                                {"x": 280, "y": 360},
                                [360, 280],
                                {"x": 440, "y": 350},
                                [520, 300],
                            ],
                            "smooth": True,
                            "closed": False,
                            "step_px": 4.0,
                        },
                        {
                            "points": [
                                [250, 450],
                                [450, 450],
                                [450, 600],
                                [250, 600],
                            ],
                            "smooth": False,
                            "closed": True,
                            "step_px": 5.0,
                        },
                        {
                            # Single-point bucket fill / highlight click
                            "points": [[350, 525]],
                        },
                    ],
                    "point_delay_ms": 0.0,
                    "stroke_delay_ms": 0.0,
                    "include_screenshot": False,
                }

                t0 = time.perf_counter()
                ds_res = await session.call_tool("draw_strokes", strokes_args)
                draw_ms = (time.perf_counter() - t0) * 1000.0
                ds_payload, _, _ = _parse_tool_result(ds_res)
                assert not _is_error(ds_res), f"draw_strokes failed: {ds_payload}"
                details = ds_payload["details"]
                assert details["stroke_count"] == 3
                assert details["total_points_emitted"] > 20
                assert details["pre_clicks_executed"] == 2
                assert isinstance(details["elapsed_ms"], (int, float))

                # Out-of-bounds coordinates -> validation_error
                oob_res = await session.call_tool(
                    "draw_strokes",
                    {
                        "strokes": [{"points": [[-5, 500], [1050, 500]]}],
                        "include_screenshot": False,
                    },
                )
                assert _is_error(oob_res)
                oob_payload, _, _ = _parse_tool_result(oob_res)
                assert oob_payload.get("status") == "validation_error" or "validation_error" in json.dumps(oob_payload)

                # Secret redaction in audit log via type_text and batch
                secret_sk = "sk-test-secret-1234567890abcdef"
                secret_ghp = "ghp_1234567890abcdef1234567890abcdef1234"
                await session.call_tool(
                    "type_text",
                    {"text": secret_sk, "include_screenshot": False},
                )
                await session.call_tool(
                    "batch",
                    {
                        "actions": [
                            {"action": "type_text", "text": secret_ghp},
                        ],
                    },
                )

                return {
                    "draw_strokes_ms": draw_ms,
                    "stroke_count": details["stroke_count"],
                    "total_points_emitted": details["total_points_emitted"],
                    "pre_clicks_executed": details["pre_clicks_executed"],
                    "server_elapsed_ms": details["elapsed_ms"],
                    "secret_sk": secret_sk,
                    "secret_ghp": secret_ghp,
                }

    with _dummy_visible_window():
        info = asyncio.run(_run())

    audit_text = audit_p.read_text(encoding="utf-8")
    assert info["secret_sk"] not in audit_text, "sk-... secret leaked into audit.jsonl!"
    assert info["secret_ghp"] not in audit_text, "ghp_... secret leaked into audit.jsonl!"
    assert "[REDACTED:" in audit_text

    print(
        f"\n[BENCHMARK] draw_strokes (3 strokes, {info['total_points_emitted']} pts, "
        f"{info['pre_clicks_executed']} pre_clicks): roundtrip={info['draw_strokes_ms']:.2f} ms, "
        f"server_elapsed={info['server_elapsed_ms']:.2f} ms"
    )


@pytest.mark.skipif(not NATIVE_EXE.is_file(), reason="Native binary bin/agy-computer-use.exe not built")
def test_native_mcp_draw_strokes_unapproved_refused(tmp_path: Path) -> None:
    """Verify draw_strokes refuses safely when allow_unapproved=false & auto_prompt_on_first_action=false."""
    cfg_p, _lock_p, _audit_p, _startup_p = _write_test_config(
        tmp_path,
        name="draw_unapproved.toml",
        dry_run=True,
        allow_unapproved=False,
        auto_prompt=False,
    )

    async def _run() -> None:
        params = StdioServerParameters(
            command=str(NATIVE_EXE),
            args=["--config", str(cfg_p), "--dry-run"],
            cwd=str(REPO_ROOT),
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                res = await session.call_tool(
                    "draw_strokes",
                    {
                        "strokes": [{"points": [[250, 300], [350, 350]]}],
                        "include_screenshot": False,
                    },
                )
                assert _is_error(res) is True
                payload, _, _ = _parse_tool_result(res)
                dumped = json.dumps(payload).lower()
                assert (
                    payload.get("status") in {"approval_required", "denied", "always_excluded", "policy_blocked"}
                    or "unapproved" in dumped
                    or "approval" in dumped
                    or "excluded" in dumped
                ), f"Unexpected refusal payload: {payload}"

    with _dummy_visible_window():
        asyncio.run(_run())


@pytest.mark.skipif(not NATIVE_EXE.is_file(), reason="Native binary bin/agy-computer-use.exe not built")
def test_native_mcp_concurrent_session_lock_refused(tmp_path: Path) -> None:
    """Verify a second instance sharing lock_file exits with code 1 and logs lock_status='refused'."""
    shared_lock = tmp_path / "shared.lock"
    cfg1, _, _, startup1 = _write_test_config(
        tmp_path,
        name="instance1.toml",
        dry_run=True,
        lock_file=shared_lock,
        startup_log=tmp_path / "startup1.log",
    )
    cfg2, _, _, startup2 = _write_test_config(
        tmp_path,
        name="instance2.toml",
        dry_run=True,
        lock_file=shared_lock,
        startup_log=tmp_path / "startup2.log",
    )

    async def _run() -> None:
        params = StdioServerParameters(
            command=str(NATIVE_EXE),
            args=["--config", str(cfg1), "--dry-run"],
            cwd=str(REPO_ROOT),
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                s1 = _parse_startup_log(startup1)
                assert s1["lock_status"] == "acquired"

                # Launch second concurrent instance pointing at the exact same lock_file
                proc2 = subprocess.run(
                    [str(NATIVE_EXE), "--config", str(cfg2), "--dry-run"],
                    cwd=str(REPO_ROOT),
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert proc2.returncode == 1, f"Expected exit code 1, got {proc2.returncode}: {proc2.stderr}"
                assert startup2.is_file()
                s2 = _parse_startup_log(startup2)
                assert s2["lock_status"] == "refused"

    asyncio.run(_run())


@pytest.mark.skipif(not NATIVE_EXE.is_file(), reason="Native binary bin/agy-computer-use.exe not built")
def test_native_mcp_launch_app_dry_run_and_safety(tmp_path: Path) -> None:
    """Verify launch_app dry-run, dangerous URI refusal, and always_excluded refusal over stdio."""
    cfg_p, _, _, _ = _write_test_config(
        tmp_path,
        name="launch_app.toml",
        dry_run=True,
        allow_unapproved=False,
        auto_prompt=False,
    )

    async def _run() -> None:
        params = StdioServerParameters(
            command=str(NATIVE_EXE),
            args=["--config", str(cfg_p), "--dry-run"],
            cwd=str(REPO_ROOT),
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                # Valid https URL in dry-run
                r_url = await session.call_tool(
                    "launch_app",
                    {"target": "https://www.youtube.com", "include_screenshot": False},
                )
                assert not _is_error(r_url)
                p_url, _, _ = _parse_tool_result(r_url)
                assert p_url["status"] == "dry_run"
                assert p_url["target"] == "https://www.youtube.com"

                # Valid desktop app in dry-run
                r_app = await session.call_tool(
                    "launch_app",
                    {"target": "msedge", "include_screenshot": False},
                )
                assert not _is_error(r_app)
                p_app, _, _ = _parse_tool_result(r_app)
                assert p_app["status"] == "dry_run"

                # Dangerous URI scheme refused
                r_js = await session.call_tool(
                    "launch_app",
                    {"target": "javascript:alert(1)", "include_screenshot": False},
                )
                assert _is_error(r_js)
                p_js, _, _ = _parse_tool_result(r_js)
                assert p_js["status"] == "validation_error"

                # Always-excluded host app refused
                r_excl = await session.call_tool(
                    "launch_app",
                    {"target": "antigravity.exe", "include_screenshot": False},
                )
                assert _is_error(r_excl)
                p_excl, _, _ = _parse_tool_result(r_excl)
                assert p_excl["status"] == "always_excluded"

    asyncio.run(_run())
