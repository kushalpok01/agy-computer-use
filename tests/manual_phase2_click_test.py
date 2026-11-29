"""Manual Phase 2 desktop verification: 9-target click accuracy through MCP server.

Run in an interactive Windows desktop terminal (NOT inside sandbox):
    d:\\t\\.venv\\Scripts\\python.exe d:\\t\\tests\\manual_phase2_click_test.py
"""

from __future__ import annotations

import asyncio
import json
import math
import os
from pathlib import Path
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


MAX_ERROR_PX = 5.0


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
        root.title("Phase 2 Manual Click Accuracy Test (T1..T9)")
        win_w, win_h = 600, 600
        screen_w = root.winfo_screenwidth()
        screen_h = root.winfo_screenheight()
        pos_x = max(0, (screen_w - win_w) // 2)
        pos_y = max(0, (screen_h - win_h) // 2)
        root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")
        root.attributes("-topmost", True)

        canvas = tk.Canvas(root, width=win_w, height=win_h, bg="#181818", highlightthickness=0)
        canvas.pack(fill="both", expand=True)

        clicks: list[tuple[int, int]] = []

        def _on_click(event: tk.Event[tk.Canvas]) -> None:
            clicks.append((int(event.x), int(event.y)))

        canvas.bind("<Button-1>", _on_click)

        targets: list[tuple[str, int, int]] = []
        grid_positions = [120, 300, 480]
        half = 18
        idx = 1
        for gy in grid_positions:
            for gx in grid_positions:
                label = f"T{idx}"
                idx += 1
                canvas.create_rectangle(
                    gx - half,
                    gy - half,
                    gx + half,
                    gy + half,
                    fill="#2563eb",
                    outline="#f8fafc",
                    width=2,
                )
                canvas.create_text(gx, gy, text=label, fill="#ffffff", font=("Segoe UI", 11, "bold"))
                targets.append((label, gx, gy))

        try:
            root.lift()
            root.focus_force()
            root.update_idletasks()
            root.update()
            time.sleep(0.25)
            root.update()

            canvas_rx = canvas.winfo_rootx()
            canvas_ry = canvas.winfo_rooty()

            planned: list[tuple[str, int, int, float, float]] = []
            for label, cx, cy in targets:
                mx, my = mapper.screen_to_model(canvas_rx + cx, canvas_ry + cy)
                planned.append((label, cx, cy, mx, my))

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
                    max_actions_per_minute=60,
                    max_actions_without_change=50,
                    lock_file=lock_path,
                    audit_log_path=audit_path,
                ),
                input=InputConfig(dry_run=True, allow_unapproved=False, post_action_delay=0.0),
            )
            dry_approval = ApprovalManager(
                always_exclude_processes=(),
                dialog_fn=lambda _: True,
                self_ancestor_pids=ancestor_pids,
                auto_prompt=True,
            )
            dry_svc = ComputerUseService(
                config=dry_cfg,
                approval_manager=dry_approval,
                release_hardware_inputs=False,
                active_mapper=mapper,
            )
            dry_mcp, _ = create_server(config=dry_cfg, service=dry_svc)

            print("\n=== DRY-RUN PLAN (no real OS input) ===")
            try:
                for label, cx, cy, mx, my in planned:
                    res = _call_tool_pumping_tk(root, dry_mcp, "click", {"x": mx, "y": my, "button": "left"})
                    payload = _parse_payload(res)
                    status = payload.get("status")
                    print(
                        f"  {label}: canvas=({cx}, {cy}) model=({mx}, {my}) "
                        f"planned_screen={payload.get('screen_coords')} status={status}"
                    )
                    assert status == "dry_run", f"Expected dry_run status, got {payload!r}"
            finally:
                dry_svc.session_lock.release()

            confirm = input("\nType YES to enable real clicks and click all 9 targets: ").strip()
            if confirm != "YES":
                print("Aborted by user before live input (did not type exact 'YES').")
                return 0

            live_cfg = AppConfig(
                capture=dry_cfg.capture,
                safety=SafetyConfig(
                    max_actions_per_minute=60,
                    max_actions_without_change=50,
                    lock_file=lock_path,
                    audit_log_path=audit_path,
                ),
                input=InputConfig(
                    dry_run=False,
                    allow_unapproved=True,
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

            failures = 0
            print("\n=== LIVE CLICK RESULTS ===")
            print(f"{'Target':<8} {'Expected':<14} {'Actual':<14} {'Error(px)':<10} {'Status'}")
            print("-" * 60)
            try:
                for label, cx, cy, mx, my in planned:
                    clicks.clear()
                    root.lift()
                    root.update()

                    res = _call_tool_pumping_tk(root, live_mcp, "click", {"x": mx, "y": my, "button": "left"})
                    payload = _parse_payload(res)

                    deadline = time.monotonic() + 0.5
                    while not clicks and time.monotonic() < deadline:
                        root.update()
                        time.sleep(0.01)

                    if not clicks:
                        failures += 1
                        print(
                            f"{label:<8} ({cx:>3}, {cy:>3})     {'NONE':<14} {'N/A':<10} "
                            f"FAIL (tool={payload.get('status')})"
                        )
                        continue

                    rx, ry = clicks[-1]
                    err = math.hypot(rx - cx, ry - cy)
                    ok = err <= MAX_ERROR_PX
                    if not ok:
                        failures += 1
                    canvas.create_oval(
                        rx - 4,
                        ry - 4,
                        rx + 4,
                        ry + 4,
                        outline="#22c55e" if ok else "#ef4444",
                        width=2,
                    )
                    root.update()
                    print(
                        f"{label:<8} ({cx:>3}, {cy:>3})     ({rx:>3}, {ry:>3})     "
                        f"{err:>6.2f}px   {'PASS' if ok else 'FAIL'}"
                    )
            finally:
                live_svc.killswitch.stop()
                live_svc.session_lock.release()

            print(f"\nSummary: {len(planned) - failures}/{len(planned)} targets within <= {MAX_ERROR_PX:.1f}px.")
            return 0 if failures == 0 else 1
        finally:
            root.destroy()


if __name__ == "__main__":
    raise SystemExit(main())
