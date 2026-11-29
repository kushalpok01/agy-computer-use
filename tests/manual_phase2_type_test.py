"""Manual Phase 2 desktop verification: ASCII + Unicode typing via MCP server.

Run in an interactive Windows desktop terminal (NOT inside sandbox):
    d:\\t\\.venv\\Scripts\\python.exe d:\\t\\tests\\manual_phase2_type_test.py
"""

from __future__ import annotations

import asyncio
import ctypes
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import tkinter as tk
from typing import Any

from mcp.types import CallToolResult, TextContent

from agy_computer_use.approvals import ApprovalManager, get_self_ancestor_pids
from agy_computer_use.capture import ScreenCapture, enable_dpi_awareness
from agy_computer_use.config import AppConfig, CaptureConfig, InputConfig, SafetyConfig, load_config
from agy_computer_use.coords import CoordinateMapper
from agy_computer_use.server import ComputerUseService, create_server


TEST_TEXT = "Hello agy-computer-use! café naïve — 日本語 🚀 123"


def _parse_payload(result: CallToolResult) -> dict[str, Any]:
    for item in result.content:
        if isinstance(item, TextContent):
            return json.loads(item.text)
    return result.structured_content or {}


def _tk_top_hwnd(root: tk.Tk) -> int:
    if sys.platform == "win32":
        hwnd = int(ctypes.WinDLL("user32", use_last_error=False).GetAncestor(root.winfo_id(), 2) or 0)
        if hwnd:
            return hwnd
    return int(root.winfo_id())


def _call_tool_pumping_tk(
    root: tk.Tk,
    mcp_server: Any,
    tool_name: str,
    arguments: dict[str, Any],
) -> CallToolResult:
    """Run MCP tool call on a worker thread while pumping Tk events to prevent WM_GETTEXT deadlocks."""
    box: dict[str, Any] = {}

    def _worker() -> None:
        try:
            box["result"] = asyncio.run(mcp_server.call_tool(tool_name, arguments))
        except BaseException as exc:
            box["error"] = exc

    worker = threading.Thread(target=_worker, daemon=True)
    worker.start()
    while worker.is_alive():
        root.update()
        time.sleep(0.01)
    worker.join()
    if "error" in box:
        raise box["error"]
    return box["result"]


def _build_mapper(cfg: AppConfig) -> CoordinateMapper:
    cap = ScreenCapture(
        coordinate_mode=cfg.capture.coordinate_mode,
        max_long_edge=cfg.capture.max_long_edge,
        image_format=cfg.capture.image_format,
        jpeg_quality=cfg.capture.jpeg_quality,
        monitor_index=cfg.capture.monitor_index,
        always_exclude_processes=(),
    )
    geometry = cap.get_geometry()
    return CoordinateMapper(
        geometry,
        mode=cfg.capture.coordinate_mode,
        max_long_edge=cfg.capture.max_long_edge,
    )


def main() -> int:
    enable_dpi_awareness()

    base_cfg = load_config()
    mapper = _build_mapper(base_cfg)

    with tempfile.TemporaryDirectory(prefix="agy_manual_p2_") as tmp:
        tmp_dir = Path(tmp)
        lock_path = str(tmp_dir / "manual.lock")
        audit_path = str(tmp_dir / "audit.jsonl")

        root = tk.Tk()
        window_title = "Phase 2 Manual Unicode Type Test"
        root.title(window_title)
        win_w, win_h = 720, 260
        screen_w = root.winfo_screenwidth()
        screen_h = root.winfo_screenheight()
        pos_x = max(0, (screen_w - win_w) // 2)
        pos_y = max(0, (screen_h - win_h) // 2)
        root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")
        root.attributes("-topmost", True)

        label = tk.Label(
            root,
            text="Target Tkinter Text Widget (only this window will be clicked and typed into):",
            font=("Segoe UI", 10, "bold"),
            pady=6,
        )
        label.pack()

        text_widget = tk.Text(root, height=6, width=72, font=("Segoe UI", 12))
        text_widget.pack(padx=16, pady=12, fill="both", expand=True)

        try:
            root.lift()
            root.focus_force()
            text_widget.focus_set()
            root.update_idletasks()
            root.update()
            time.sleep(0.25)
            root.update()

            tx = text_widget.winfo_rootx() + text_widget.winfo_width() // 2
            ty = text_widget.winfo_rooty() + text_widget.winfo_height() // 2
            mx, my = mapper.screen_to_model(tx, ty)

            ancestor_pids = get_self_ancestor_pids() - {os.getpid()}
            dry_cfg = AppConfig(
                capture=CaptureConfig(
                    coordinate_mode=base_cfg.capture.coordinate_mode,
                    max_long_edge=base_cfg.capture.max_long_edge,
                    image_format=base_cfg.capture.image_format,
                    jpeg_quality=base_cfg.capture.jpeg_quality,
                    monitor_index=base_cfg.capture.monitor_index,
                    always_exclude_processes=(),
                ),
                safety=SafetyConfig(
                    max_actions_per_minute=30,
                    max_actions_without_change=50,
                    lock_file=lock_path,
                    audit_log_path=audit_path,
                ),
                input=InputConfig(dry_run=True, allow_unapproved=False, post_action_delay=0.0),
            )
            root_hwnd = _tk_top_hwnd(root)
            dry_approval = ApprovalManager(
                always_exclude_processes=(),
                dialog_fn=lambda _: True,
                self_ancestor_pids=ancestor_pids,
                auto_prompt=True,
                foreground_hwnd_fn=lambda: root_hwnd,
            )
            dry_svc = ComputerUseService(
                config=dry_cfg,
                approval_manager=dry_approval,
                release_hardware_inputs=False,
                active_mapper=mapper,
            )
            dry_mcp, _ = create_server(config=dry_cfg, service=dry_svc)

            try:
                dry_click = _parse_payload(
                    _call_tool_pumping_tk(root, dry_mcp, "click", {"x": mx, "y": my, "button": "left"})
                )
                dry_type = _parse_payload(
                    _call_tool_pumping_tk(root, dry_mcp, "type_text", {"text": TEST_TEXT})
                )
            finally:
                dry_svc.session_lock.release()

            print("\n=== DRY-RUN PLAN (no real OS input) ===")
            print(f"  target window: {window_title!r} (widget center screen=({tx}, {ty}))")
            print(f"  planned click: model=({mx}, {my}) screen={dry_click.get('screen_coords')} status={dry_click.get('status')}")
            print(f"  planned type_text payload: {TEST_TEXT!r} status={dry_type.get('status')}")
            assert dry_click.get("status") == "dry_run", f"Expected dry_run click status, got {dry_click!r}"
            assert dry_type.get("status") == "dry_run", f"Expected dry_run type status, got {dry_type!r}"

            confirm = input("\nType YES to enable real typing into the Tkinter window: ").strip()
            if confirm != "YES":
                print("Aborted by user before live input (did not type exact 'YES').")
                return 0

            live_cfg = AppConfig(
                capture=dry_cfg.capture,
                safety=SafetyConfig(
                    max_actions_per_minute=30,
                    max_actions_without_change=50,
                    lock_file=lock_path,
                    audit_log_path=audit_path,
                ),
                input=InputConfig(
                    dry_run=False,
                    allow_unapproved=True,
                    type_chunk_size=base_cfg.input.type_chunk_size,
                    type_chunk_delay=base_cfg.input.type_chunk_delay,
                    post_action_delay=0.05,
                ),
            )
            live_approval = ApprovalManager(
                always_exclude_processes=(),
                dialog_fn=lambda _: True,
                self_ancestor_pids=ancestor_pids,
                auto_prompt=True,
            )
            live_svc = ComputerUseService(
                config=live_cfg,
                approval_manager=live_approval,
                release_hardware_inputs=True,
                active_mapper=mapper,
            )
            live_mcp, _ = create_server(config=live_cfg, service=live_svc)
            live_svc.killswitch.start()

            try:
                root.lift()
                text_widget.focus_set()
                root.update()

                click_res = _parse_payload(
                    _call_tool_pumping_tk(root, live_mcp, "click", {"x": mx, "y": my, "button": "left"})
                )
                root.update()
                type_res = _parse_payload(
                    _call_tool_pumping_tk(root, live_mcp, "type_text", {"text": TEST_TEXT})
                )

                deadline = time.monotonic() + 0.5
                while time.monotonic() < deadline:
                    root.update()
                    if text_widget.get("1.0", "end-1c") == TEST_TEXT:
                        break
                    time.sleep(0.02)
            finally:
                live_svc.killswitch.stop()
                live_svc.session_lock.release()

            actual = text_widget.get("1.0", "end-1c")
            exact = actual == TEST_TEXT
            print("\n=== LIVE UNICODE TYPE RESULT ===")
            print(f"  click status:     {click_res.get('status')}")
            print(f"  type_text status: {type_res.get('status')}")
            print(f"  expected: {TEST_TEXT!r}")
            print(f"  actual:   {actual!r}")
            print(f"  exact match: {exact}")
            if not exact:
                for idx, (ec, ac) in enumerate(zip(TEST_TEXT, actual)):
                    if ec != ac:
                        print(
                            f"  first diff at index {idx}: expected {ec!r} (U+{ord(ec):04X}), "
                            f"got {ac!r} (U+{ord(ac):04X})"
                        )
                        break
                if len(TEST_TEXT) != len(actual):
                    print(f"  length mismatch: expected {len(TEST_TEXT)}, got {len(actual)}")
            return 0 if exact else 1
        finally:
            root.destroy()


if __name__ == "__main__":
    raise SystemExit(main())
