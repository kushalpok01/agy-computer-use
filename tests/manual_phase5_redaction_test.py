"""Manual Phase 5 desktop verification: normal vs password-field audit redaction.

Run in an interactive Windows desktop terminal (NOT inside sandbox):
    d:\\t\\.venv\\Scripts\\python.exe d:\\t\\tests\\manual_phase5_redaction_test.py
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
from agy_computer_use.audit import AuditLogger
from agy_computer_use.capture import ScreenCapture, enable_dpi_awareness
from agy_computer_use.config import AppConfig, CaptureConfig, InputConfig, SafetyConfig, load_config
from agy_computer_use.coords import CoordinateMapper
from agy_computer_use.server import ComputerUseService, create_server


NORMAL_TEXT = "Hello-Normal-123"
DUMMY_PASSWORD = "Dummy-Pass-123"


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

    with tempfile.TemporaryDirectory(prefix="agy_manual_p5_") as tmp:
        tmp_dir = Path(tmp)
        lock_path = str(tmp_dir / "manual_p5.lock")
        audit_path = tmp_dir / "audit.jsonl"

        root = tk.Tk()
        root.title("Notes Input Test")
        win_w, win_h = 560, 260
        screen_w = root.winfo_screenwidth()
        screen_h = root.winfo_screenheight()
        pos_x = max(0, (screen_w - win_w) // 2)
        pos_y = max(0, (screen_h - win_h) // 2)
        root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")
        root.attributes("-topmost", True)

        tk.Label(root, text="Normal Entry ('Notes Input Test'):", font=("Segoe UI", 10, "bold")).pack(pady=(16, 4))
        normal_entry = tk.Entry(root, width=40, font=("Segoe UI", 11))
        normal_entry.pack(pady=4)

        tk.Label(root, text="Password Entry ('Password Input Test'):", font=("Segoe UI", 10, "bold")).pack(pady=(16, 4))
        password_entry = tk.Entry(root, show="*", width=40, font=("Segoe UI", 11))
        password_entry.pack(pady=4)

        try:
            root.lift()
            root.focus_force()
            normal_entry.focus_set()
            root.update_idletasks()
            root.update()
            time.sleep(0.25)
            root.update()

            nx = normal_entry.winfo_rootx() + normal_entry.winfo_width() // 2
            ny = normal_entry.winfo_rooty() + normal_entry.winfo_height() // 2
            px = password_entry.winfo_rootx() + password_entry.winfo_width() // 2
            py = password_entry.winfo_rooty() + password_entry.winfo_height() // 2

            n_mx, n_my = mapper.screen_to_model(nx, ny)
            p_mx, p_my = mapper.screen_to_model(px, py)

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
                    audit_log_path=str(tmp_dir / "dry_audit.jsonl"),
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
                dry_click_n = _parse_payload(
                    _call_tool_pumping_tk(root, dry_mcp, "click", {"x": n_mx, "y": n_my, "button": "left"})
                )
                dry_type_n = _parse_payload(
                    _call_tool_pumping_tk(root, dry_mcp, "type_text", {"text": NORMAL_TEXT})
                )
                dry_click_p = _parse_payload(
                    _call_tool_pumping_tk(root, dry_mcp, "click", {"x": p_mx, "y": p_my, "button": "left"})
                )
                dry_type_p = _parse_payload(
                    _call_tool_pumping_tk(root, dry_mcp, "type_text", {"text": DUMMY_PASSWORD})
                )
            finally:
                dry_svc.session_lock.release()

            print("\n=== DRY-RUN PLAN (no real OS input) ===")
            print(
                f"  1. Click & type into normal entry ('Notes Input Test'): "
                f"text={NORMAL_TEXT!r} click_status={dry_click_n.get('status')} type_status={dry_type_n.get('status')}"
            )
            print(
                f"  2. Click & type into password entry ('Password Input Test'): "
                f"text={DUMMY_PASSWORD!r} click_status={dry_click_p.get('status')} type_status={dry_type_p.get('status')}"
            )
            for payload in (dry_click_n, dry_type_n, dry_click_p, dry_type_p):
                assert payload.get("status") == "dry_run", f"Expected dry_run status, got {payload!r}"

            confirm = input("\nType YES to enable real typing and verify audit.jsonl redaction: ").strip()
            if confirm != "YES":
                print("Aborted by user before live input (did not type exact 'YES').")
                return 0

            live_cfg = AppConfig(
                capture=dry_cfg.capture,
                safety=SafetyConfig(
                    max_actions_per_minute=30,
                    max_actions_without_change=50,
                    lock_file=lock_path,
                    audit_log_path=str(audit_path),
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
                # 1. Normal field under neutral window title
                root.title("Notes Input Test")
                root.lift()
                normal_entry.focus_set()
                root.update()
                _parse_payload(_call_tool_pumping_tk(root, live_mcp, "click", {"x": n_mx, "y": n_my, "button": "left"}))
                root.update()
                _parse_payload(_call_tool_pumping_tk(root, live_mcp, "type_text", {"text": NORMAL_TEXT}))
                root.update()

                # 2. Password field under password window title
                root.title("Password Input Test")
                root.lift()
                password_entry.focus_set()
                root.update()
                _parse_payload(_call_tool_pumping_tk(root, live_mcp, "click", {"x": p_mx, "y": p_my, "button": "left"}))
                root.update()
                _parse_payload(_call_tool_pumping_tk(root, live_mcp, "type_text", {"text": DUMMY_PASSWORD}))
                root.update()
            finally:
                live_svc.killswitch.stop()
                live_svc.session_lock.release()

            disk_text = audit_path.read_text(encoding="utf-8")
            entries = AuditLogger(audit_path).read_entries()
            type_entries = [e for e in entries if e.tool == "type_text"]

            print("\n=== AUDIT LOG ENTRIES (type_text) ===")
            for idx, entry in enumerate(type_entries, 1):
                print(
                    f"  Entry {idx}: redacted={entry.redacted} reason={entry.redaction_reason!r} "
                    f"args={entry.args}"
                )

            assert len(type_entries) >= 2, f"Expected >= 2 type_text audit entries, got {len(type_entries)}"
            normal_entry_log = type_entries[0]
            pass_entry_log = type_entries[1]

            assert normal_entry_log.redacted is False, f"Normal entry unexpectedly redacted: {normal_entry_log}"
            assert normal_entry_log.args.get("text") == NORMAL_TEXT
            assert pass_entry_log.redacted is True, f"Password entry was NOT redacted: {pass_entry_log}"
            assert "[REDACTED:" in str(pass_entry_log.args.get("text", ""))
            assert DUMMY_PASSWORD not in disk_text, "Plaintext dummy password leaked into audit.jsonl!"

            print("\nPASS: Normal text logged unredacted; Dummy-Pass-123 redacted in audit.jsonl.")
            return 0
        finally:
            root.destroy()


if __name__ == "__main__":
    raise SystemExit(main())
