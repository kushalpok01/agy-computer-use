"""Manual Phase 2 desktop verification: slow drag interrupted by Esc / Ctrl+Shift+Q kill switch.

Run in an interactive Windows desktop terminal (NOT inside sandbox):
    d:\\t\\.venv\\Scripts\\python.exe d:\\t\\tests\\manual_phase2_killswitch_test.py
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

from agy_computer_use.approvals import ApprovalManager, get_self_ancestor_pids
from agy_computer_use.capture import ScreenCapture, enable_dpi_awareness
from agy_computer_use.config import AppConfig, CaptureConfig, InputConfig, SafetyConfig, load_config
from agy_computer_use.coords import CoordinateMapper
from agy_computer_use.server import ComputerUseService, create_server


MAX_ABORT_LATENCY_MS = 500.0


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
        root.title("Phase 2 Manual Kill-Switch Drag Test")
        win_w, win_h = 800, 400
        screen_w = root.winfo_screenwidth()
        screen_h = root.winfo_screenheight()
        pos_x = max(0, (screen_w - win_w) // 2)
        pos_y = max(0, (screen_h - win_h) // 2)
        root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")
        root.attributes("-topmost", True)

        canvas = tk.Canvas(root, width=win_w, height=win_h, bg="#181818", highlightthickness=0)
        canvas.pack(fill="both", expand=True)

        start_cx, start_cy = 100, 200
        end_cx, end_cy = 700, 200
        canvas.create_line(start_cx, start_cy, end_cx, end_cy, fill="#475569", dash=(6, 4), width=3)
        canvas.create_oval(start_cx - 10, start_cy - 10, start_cx + 10, start_cy + 10, fill="#22c55e", outline="")
        canvas.create_oval(end_cx - 10, end_cy - 10, end_cx + 10, end_cy + 10, fill="#ef4444", outline="")
        canvas.create_text(
            win_w // 2,
            60,
            text="Slow 5.0s drag: press Esc or Ctrl+Shift+Q mid-drag to abort!",
            fill="#f8fafc",
            font=("Segoe UI", 14, "bold"),
        )

        events: dict[str, Any] = {"down": 0, "motion": 0, "up": 0, "last_pos": None}

        def _on_down(event: tk.Event[tk.Canvas]) -> None:
            events["down"] += 1
            events["last_pos"] = (event.x, event.y)

        def _on_motion(event: tk.Event[tk.Canvas]) -> None:
            events["motion"] += 1
            prev = events["last_pos"]
            if prev is not None:
                canvas.create_line(prev[0], prev[1], event.x, event.y, fill="#38bdf8", width=3)
            events["last_pos"] = (event.x, event.y)

        def _on_up(_event: tk.Event[tk.Canvas]) -> None:
            events["up"] += 1

        canvas.bind("<ButtonPress-1>", _on_down)
        canvas.bind("<B1-Motion>", _on_motion)
        canvas.bind("<ButtonRelease-1>", _on_up)

        try:
            root.lift()
            root.focus_force()
            root.update_idletasks()
            root.update()
            time.sleep(0.25)
            root.update()

            canvas_rx = canvas.winfo_rootx()
            canvas_ry = canvas.winfo_rooty()
            mx1, my1 = mapper.screen_to_model(canvas_rx + start_cx, canvas_ry + start_cy)
            mx2, my2 = mapper.screen_to_model(canvas_rx + end_cx, canvas_ry + end_cy)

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
                    killswitch_key=base_cfg.safety.killswitch_key,
                    killswitch_secondary_combo=base_cfg.safety.killswitch_secondary_combo,
                    max_actions_per_minute=30,
                    max_actions_without_change=50,
                    lock_file=lock_path,
                    audit_log_path=audit_path,
                ),
                input=InputConfig(
                    dry_run=True,
                    allow_unapproved=False,
                    drag_duration=5.0,
                    drag_steps=100,
                    post_action_delay=0.0,
                ),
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

            try:
                dry_res = _call_tool_pumping_tk(
                    root,
                    dry_mcp,
                    "drag",
                    {"x1": mx1, "y1": my1, "x2": mx2, "y2": my2, "duration": 5.0, "steps": 100},
                )
                dry_payload = _parse_payload(dry_res)
            finally:
                dry_svc.session_lock.release()

            print("\n=== DRY-RUN PLAN (no real OS input) ===")
            print(
                f"  drag start_model=({mx1}, {my1}) end_model=({mx2}, {my2}) "
                f"start_screen={dry_payload.get('screen_coords')} "
                f"end_screen={dry_payload.get('end_screen_coords')} "
                f"duration=5.0s steps=100 status={dry_payload.get('status')}"
            )
            assert dry_payload.get("status") == "dry_run", f"Expected dry_run status, got {dry_payload!r}"

            confirm = input(
                "\nType YES to start live slow drag (press Esc or Ctrl+Shift+Q mid-drag to abort): "
            ).strip()
            if confirm != "YES":
                print("Aborted by user before live input (did not type exact 'YES').")
                return 0

            live_cfg = AppConfig(
                capture=dry_cfg.capture,
                safety=SafetyConfig(
                    killswitch_key=base_cfg.safety.killswitch_key,
                    killswitch_secondary_combo=base_cfg.safety.killswitch_secondary_combo,
                    max_actions_per_minute=30,
                    max_actions_without_change=50,
                    lock_file=lock_path,
                    audit_log_path=audit_path,
                ),
                input=InputConfig(
                    dry_run=False,
                    allow_unapproved=True,
                    drag_duration=5.0,
                    drag_steps=100,
                    post_action_delay=0.0,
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

            abort_timestamps: list[float] = []

            def _on_abort_release() -> None:
                abort_timestamps.append(time.monotonic())

            live_svc.abort_state.register_release_callback(_on_abort_release)
            live_svc.killswitch.start()

            outcome: dict[str, Any] = {}

            def _run_drag() -> None:
                res = asyncio.run(
                    live_mcp.call_tool(
                        "drag",
                        {"x1": mx1, "y1": my1, "x2": mx2, "y2": my2, "duration": 5.0, "steps": 100},
                    )
                )
                outcome["return_ts"] = time.monotonic()
                outcome["payload"] = _parse_payload(res)

            try:
                root.lift()
                root.update()
                worker = threading.Thread(target=_run_drag, daemon=True)
                worker.start()
                while worker.is_alive():
                    root.update()
                    time.sleep(0.02)
                worker.join(timeout=1.0)

                pump_until = time.monotonic() + 0.25
                while time.monotonic() < pump_until:
                    root.update()
                    time.sleep(0.01)
            finally:
                live_svc.killswitch.stop()
                live_svc.session_lock.release()

            payload = outcome.get("payload", {})
            print("\n=== LIVE KILL-SWITCH DRAG RESULT ===")
            print(f"  tool status: {payload.get('status')}")
            print(f"  canvas events: down={events['down']}, motion={events['motion']}, up={events['up']}")

            if payload.get("status") != "aborted_by_user":
                print("  NOTE: Drag finished without kill-switch abort (did you press Esc or Ctrl+Shift+Q?).")
                return 1

            if not abort_timestamps or "return_ts" not in outcome:
                print("  ERROR: Missing abort or return timestamp.")
                return 1

            elapsed_ms = (outcome["return_ts"] - abort_timestamps[0]) * 1000.0
            within_budget = elapsed_ms < MAX_ABORT_LATENCY_MS
            button_released = events["up"] >= 1
            print(f"  abort->return latency: {elapsed_ms:.1f} ms (limit < {MAX_ABORT_LATENCY_MS:.0f} ms)")
            print(f"  mouse button released on canvas: {button_released}")
            return 0 if (within_budget and button_released) else 1
        finally:
            root.destroy()


if __name__ == "__main__":
    raise SystemExit(main())
