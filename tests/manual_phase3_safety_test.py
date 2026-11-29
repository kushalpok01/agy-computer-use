"""Manual Phase 3 desktop verification: native dialogs, window isolation, session lock, and audit redaction.

Run in an interactive Windows desktop terminal (NOT inside sandbox):
    d:\\t\\.venv\\Scripts\\python.exe d:\\t\\tests\\manual_phase3_safety_test.py
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import tkinter as tk
from typing import Any

from mcp.types import CallToolResult, TextContent

from agy_computer_use.approvals import (
    ApprovalManager,
    WindowIsolator,
    build_approval_prompt,
    get_self_ancestor_pids,
    native_confirmation_dialog,
)
from agy_computer_use.audit import AuditLogger
from agy_computer_use.capture import ScreenCapture, enable_dpi_awareness, list_visible_windows
from agy_computer_use.config import AppConfig, CaptureConfig, InputConfig, SafetyConfig, load_config
from agy_computer_use.lock import SessionLock, SessionLockHeldError
from agy_computer_use.server import ComputerUseService, create_server


TEST_SECRET = "SuperSecretTestPass!123"


def _parse_payload(result: CallToolResult) -> dict[str, Any]:
    for item in result.content:
        if isinstance(item, TextContent):
            return json.loads(item.text)
    return result.structured_content or {}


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


def _print_dry_run_plan(base_cfg: AppConfig) -> None:
    ps_preview = build_approval_prompt(
        "powershell.exe",
        "click_only",
        "terminal",
        True,
    )
    print("\n=== DRY-RUN PLAN (no dialogs, no live isolation, no disk writes yet) ===")
    print("1. Native confirmation dialog check:")
    print("   - Will build prompt for 'python.exe' (tier='full', category='general') and show native Yes/No dialog.")
    print("   - Extra warning preview for 'powershell.exe' (tier='click_only', category='terminal'):")
    print(f"     title={ps_preview.title!r}")
    print(f"     has_extra_warning={ps_preview.has_extra_warning}")
    print(f"     warning_text={ps_preview.warning_text!r}")
    print("2. Window isolation check:")
    print("   - Will launch a Tkinter test window, capture screenshot BEFORE approval (confirming window is masked/excluded),")
    print("     approve 'python.exe' via request_app_access, and capture AFTER approval.")
    print("3. Single-session lock check:")
    print("   - Will acquire SessionLock on a temp lock file and verify a second SessionLock raises SessionLockHeldError.")
    print("4. Password-field audit log redaction check:")
    print("   - Will focus a Tkinter Entry(show='*') inside 'Login - Password Test', call AuditLogger.log_action(tool='type_text'),")
    print(f"     and verify '[REDACTED:' is written and {TEST_SECRET!r} never appears in audit.jsonl.")
    print(f"   - Active isolation mode from config: {base_cfg.safety.window_isolation_mode!r}")


def _check_native_confirmation_dialog() -> bool:
    print("\n=== CHECK 1: Native Confirmation Dialog ===")
    ps_prompt = build_approval_prompt("powershell.exe", "click_only", "terminal", True)
    print("PowerShell extra-warning prompt preview:")
    print(f"  Title: {ps_prompt.title}")
    print(f"  Warning: {ps_prompt.warning_text}")

    py_prompt = build_approval_prompt("python.exe", "full", "general", False)
    print("Showing native Win32 confirmation dialog for 'python.exe' (tier='full')...")
    approved = native_confirmation_dialog(py_prompt)
    decision_label = "approved" if approved else "denied"
    print(f"  User decision for python.exe: {decision_label}")
    return True


def _check_window_isolation(base_cfg: AppConfig, tmp_dir: Path) -> bool:
    print("\n=== CHECK 2: Window Isolation & request_app_access ===")
    root = tk.Tk()
    root.title("Phase 3 Window Isolation Test")
    root.geometry("480x260+120+120")
    root.attributes("-topmost", True)
    tk.Label(
        root,
        text="Phase 3 Window Isolation Target\n(Masked before approval, visible after approval)",
        font=("Segoe UI", 12, "bold"),
        pady=40,
    ).pack(fill="both", expand=True)

    try:
        root.lift()
        root.update_idletasks()
        root.update()
        time.sleep(0.25)
        root.update()

        # Exclude real ancestor terminal/IDE PIDs while allowing this test's python.exe window to be approved.
        ancestor_pids = get_self_ancestor_pids() - {os.getpid()}
        approval_mgr = ApprovalManager(
            always_exclude_processes=base_cfg.capture.always_exclude_processes,
            dialog_fn=native_confirmation_dialog,
            self_ancestor_pids=ancestor_pids,
            auto_prompt=False,
        )
        isolator = WindowIsolator(approval_mgr, mode="mask")

        cfg = AppConfig(
            capture=CaptureConfig(
                coordinate_mode=base_cfg.capture.coordinate_mode,
                max_long_edge=base_cfg.capture.max_long_edge,
                image_format="PNG",
                monitor_index=base_cfg.capture.monitor_index,
                always_exclude_processes=base_cfg.capture.always_exclude_processes,
            ),
            safety=SafetyConfig(
                window_isolation_mode="mask",
                lock_file=str(tmp_dir / "isolation_check.lock"),
                audit_log_path=str(tmp_dir / "isolation_audit.jsonl"),
            ),
            input=InputConfig(dry_run=True, allow_unapproved=False),
        )
        cap = ScreenCapture(
            coordinate_mode=cfg.capture.coordinate_mode,
            max_long_edge=cfg.capture.max_long_edge,
            image_format=cfg.capture.image_format,
            monitor_index=cfg.capture.monitor_index,
            always_exclude_processes=cfg.capture.always_exclude_processes,
        )
        svc = ComputerUseService(
            config=cfg,
            capture=cap,
            approval_manager=approval_mgr,
            window_isolator=isolator,
            enforce_lock=False,
        )
        mcp_server, svc = create_server(config=cfg, service=svc)

        windows_before = list_visible_windows()
        tk_hwnds = {
            w.hwnd
            for w in windows_before
            if w.pid == os.getpid() and "Phase 3 Window Isolation Test" in w.title
        }
        excluded_before = isolator.excluded_hwnds_for_capture(windows_before)
        shot_before = _parse_payload(_call_tool_pumping_tk(root, mcp_server, "screenshot", {}))
        masked_before = bool(tk_hwnds) and tk_hwnds.issubset(excluded_before)
        print(f"  Tkinter test HWNDs: {sorted(tk_hwnds)}")
        print(f"  BEFORE approval: tk_hwnd in excluded_hwnds={masked_before}, excluded_window_count={shot_before.get('excluded_window_count')}")

        print("  Requesting 'python.exe' access via MCP tool request_app_access(tier='full')...")
        req_payload = _parse_payload(
            _call_tool_pumping_tk(
                root,
                mcp_server,
                "request_app_access",
                {"app_name": "python.exe", "tier": "full"},
            )
        )
        print(f"  request_app_access status={req_payload.get('status')} allowed={req_payload.get('allowed')}")

        windows_after = list_visible_windows()
        excluded_after = isolator.excluded_hwnds_for_capture(windows_after)
        shot_after = _parse_payload(_call_tool_pumping_tk(root, mcp_server, "screenshot", {}))
        unmasked_after = bool(tk_hwnds) and tk_hwnds.isdisjoint(excluded_after)
        print(f"  AFTER approval:  tk_hwnd excluded={not unmasked_after}, excluded_window_count={shot_after.get('excluded_window_count')}")

        # Ensure any hidden windows (none in mask mode) and lock state are cleaned up
        svc.window_isolator.restore_hidden_windows(send_window_commands=False)
        return masked_before and (unmasked_after if req_payload.get("allowed") else True)
    finally:
        root.destroy()


def _check_session_lock(tmp_dir: Path) -> bool:
    print("\n=== CHECK 3: Single-Session Lock ===")
    lock_path = tmp_dir / "manual_phase3.lock"
    lock1 = SessionLock(lock_path, heartbeat_interval=2.0, stale_timeout=15.0)
    holder = lock1.acquire()
    print(f"  First SessionLock acquired: pid={holder.pid} hostname={holder.hostname!r} path={lock_path}")
    try:
        lock2 = SessionLock(lock_path, heartbeat_interval=2.0, stale_timeout=15.0)
        try:
            lock2.acquire()
            print("  ERROR: Second SessionLock unexpectedly succeeded!")
            lock2.release()
            return False
        except SessionLockHeldError as exc:
            print(f"  Second SessionLock refused as expected: {exc}")
            return True
    finally:
        lock1.release()


def _check_password_audit_redaction(tmp_dir: Path) -> bool:
    print("\n=== CHECK 4: Password-Field Audit Log Redaction ===")
    root = tk.Tk()
    root.title("Login - Password Test")
    root.geometry("420x160+180+180")
    root.attributes("-topmost", True)
    tk.Label(root, text="Password:", font=("Segoe UI", 11)).pack(pady=(20, 6))
    entry = tk.Entry(root, show="*", width=32, font=("Segoe UI", 11))
    entry.pack(pady=4)

    audit_path = tmp_dir / "audit.jsonl"
    try:
        root.lift()
        root.focus_force()
        entry.focus_set()
        root.update_idletasks()
        root.update()
        time.sleep(0.25)
        root.update()

        audit_logger = AuditLogger(audit_path)
        logged = audit_logger.log_action(
            tool="type_text",
            app="python.exe",
            args={"text": TEST_SECRET},
            result={"status": "ok", "action": "type_text"},
        )
        disk_text = audit_path.read_text(encoding="utf-8")
        has_redacted_marker = "[REDACTED:" in disk_text
        secret_absent = TEST_SECRET not in disk_text
        print(f"  Logged entry redacted={logged.redacted} reason={logged.redaction_reason!r}")
        print(f"  audit.jsonl contains '[REDACTED:': {has_redacted_marker}")
        print(f"  plaintext secret absent from audit.jsonl: {secret_absent}")
        return bool(logged.redacted and has_redacted_marker and secret_absent)
    finally:
        root.destroy()


def main() -> int:
    enable_dpi_awareness()
    base_cfg = load_config()
    _print_dry_run_plan(base_cfg)

    confirm = input("\nType YES to run all 4 interactive Phase 3 safety checks: ").strip()
    if confirm != "YES":
        print("Aborted by user before live checks (did not type exact 'YES').")
        return 0

    with tempfile.TemporaryDirectory(prefix="agy_phase3_manual_") as tmp:
        tmp_dir = Path(tmp)
        ok1 = _check_native_confirmation_dialog()
        ok2 = _check_window_isolation(base_cfg, tmp_dir)
        ok3 = _check_session_lock(tmp_dir)
        ok4 = _check_password_audit_redaction(tmp_dir)

    all_ok = ok1 and ok2 and ok3 and ok4
    print(f"\n=== SUMMARY: dialog={ok1}, isolation={ok2}, lock={ok3}, audit_redaction={ok4} ===")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
