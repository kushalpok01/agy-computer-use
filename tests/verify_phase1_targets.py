"""Phase 1 end-to-end target click accuracy verification (live and synthetic)."""

from __future__ import annotations

import argparse
from collections import deque
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from io import BytesIO
import math
import os
from pathlib import Path
import sys
import time
from typing import Any

from PIL import Image, ImageDraw

from agy_computer_use.capture import (
    ScreenCapture,
    WindowRect,
    enable_dpi_awareness,
    get_current_desktop_name,
    list_visible_windows,
)
from agy_computer_use.coords import CoordinateMode, DisplayGeometry

ARTIFACTS_DIR = Path(__file__).resolve().parent / "artifacts"
MAX_ALLOWED_ERROR_PX = 5.0
CANVAS_BG_HEX = "#181818"
CANVAS_BG_RGB = (24, 24, 24)
TARGET_SIZE_PX = 24

TARGETS: tuple[tuple[str, str, tuple[int, int, int]], ...] = (
    ("top-left", "#FF0000", (255, 0, 0)),
    ("top-right", "#00FF00", (0, 255, 0)),
    ("center", "#0000FF", (0, 0, 255)),
    ("bottom-left", "#FFFF00", (255, 255, 0)),
    ("bottom-right", "#FF00FF", (255, 0, 255)),
)


@dataclass(frozen=True)
class TargetClickResult:
    """Measured click-mapping result for one colored target."""

    layout: str
    mode: CoordinateMode
    label: str
    color_hex: str
    true_screen_x: float
    true_screen_y: float
    detected_model_px: tuple[float, float]
    model_coords: tuple[float, float]
    mapped_screen: tuple[int, int]
    observed_screen: tuple[float, float]
    error_screen_px: float
    error_capture_px: float


class _FakeGrabResult:
    """Minimal mss screenshot object carrying raw BGRA bytes."""

    def __init__(self, image: Image.Image) -> None:
        rgba = image.convert("RGBA")
        r, g, b, a = rgba.split()
        bgra = Image.merge("RGBA", (b, g, r, a))
        self.size = image.size
        self.bgra = bgra.tobytes()


class _SyntheticMSS:
    """Mock mss context returning a pre-rendered native-resolution image."""

    def __init__(self, monitor: dict[str, int], image: Image.Image) -> None:
        self.monitors = [monitor, monitor]
        self._grab_result = _FakeGrabResult(image)

    def grab(self, _monitor: dict[str, int]) -> _FakeGrabResult:
        return self._grab_result


def _detect_color_centroid(
    model_image: Image.Image,
    target_rgb: tuple[int, int, int],
    max_channel_delta: int = 55,
) -> tuple[float, float]:
    """Locate a target square's centroid inside the downscaled model PNG via 8-connected components.

    Rejects unrelated desktop distractors outside the #181818 canvas by scoring each
    connected component on the dark-canvas border ratio around its bounding box.
    """
    rgb = model_image.convert("RGB")
    width, height = rgb.size
    pixels = rgb.load()
    tr, tg, tb = target_rgb

    matching: set[tuple[int, int]] = set()
    for y in range(height):
        for x in range(width):
            r, g, b = pixels[x, y]
            if (
                abs(r - tr) <= max_channel_delta
                and abs(g - tg) <= max_channel_delta
                and abs(b - tb) <= max_channel_delta
            ):
                matching.add((x, y))

    if not matching:
        raise RuntimeError(f"Could not locate target RGB {target_rgb} in {width}x{height} model image")

    neighbors = (
        (-1, -1), (0, -1), (1, -1),
        (-1, 0),           (1, 0),
        (-1, 1),  (0, 1),  (1, 1),
    )
    unvisited = set(matching)
    components: list[list[tuple[int, int]]] = []
    while unvisited:
        start = unvisited.pop()
        queue = deque([start])
        comp: list[tuple[int, int]] = [start]
        while queue:
            cx, cy = queue.popleft()
            for dx, dy in neighbors:
                nb = (cx + dx, cy + dy)
                if nb in unvisited:
                    unvisited.remove(nb)
                    queue.append(nb)
                    comp.append(nb)
        components.append(comp)

    candidates = [c for c in components if len(c) >= 16] or components
    bg_r, bg_g, bg_b = CANVAS_BG_RGB
    bg_tol = 40

    best_score: tuple[bool, float, int] | None = None
    best_comp: list[tuple[int, int]] | None = None
    for comp in candidates:
        min_x = min(px for px, _ in comp)
        max_x = max(px for px, _ in comp)
        min_y = min(py for _, py in comp)
        max_y = max(py for _, py in comp)

        ring_total = 0
        ring_dark = 0
        for ry in range(max(0, min_y - 2), min(height, max_y + 3)):
            for rx in range(max(0, min_x - 2), min(width, max_x + 3)):
                if min_x <= rx <= max_x and min_y <= ry <= max_y:
                    continue
                ring_total += 1
                rr, rg, rb = pixels[rx, ry]
                if (
                    abs(rr - bg_r) <= bg_tol
                    and abs(rg - bg_g) <= bg_tol
                    and abs(rb - bg_b) <= bg_tol
                ):
                    ring_dark += 1

        dark_border_ratio = (ring_dark / ring_total) if ring_total > 0 else 0.0
        score = (dark_border_ratio >= 0.5, dark_border_ratio, len(comp))
        if best_score is None or score > best_score:
            best_score = score
            best_comp = comp

    assert best_comp is not None
    # Pixel index x spans [x, x + 1), so its geometric center is x + 0.5.
    mean_x = sum(px + 0.5 for px, _ in best_comp) / len(best_comp)
    mean_y = sum(py + 0.5 for _, py in best_comp) / len(best_comp)
    return mean_x, mean_y


def _model_px_to_model_coords(
    cx: float,
    cy: float,
    model_width: int,
    model_height: int,
    mode: CoordinateMode,
) -> tuple[float, float]:
    """Convert detected pixel location in the model image to model coordinate space."""
    if mode == "normalized_1000":
        return (cx / model_width) * 1000.0, (cy / model_height) * 1000.0
    return cx, cy


def _send_win32_left_click(screen_x: int, screen_y: int) -> None:
    """Inject a real left mouse click at physical virtual-screen coordinates via SendInput."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)

    sm_xvirtualscreen = 76
    sm_yvirtualscreen = 77
    sm_cxvirtualscreen = 78
    sm_cyvirtualscreen = 79

    vx = user32.GetSystemMetrics(sm_xvirtualscreen)
    vy = user32.GetSystemMetrics(sm_yvirtualscreen)
    vw = max(2, user32.GetSystemMetrics(sm_cxvirtualscreen))
    vh = max(2, user32.GetSystemMetrics(sm_cyvirtualscreen))

    norm_x = int(round(((screen_x - vx) * 65535) / (vw - 1)))
    norm_y = int(round(((screen_y - vy) * 65535) / (vh - 1)))
    norm_x = min(max(norm_x, 0), 65535)
    norm_y = min(max(norm_y, 0), 65535)

    mouseeventf_move = 0x0001
    mouseeventf_leftdown = 0x0002
    mouseeventf_leftup = 0x0004
    mouseeventf_virtualdesk = 0x4000
    mouseeventf_absolute = 0x8000

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [
            ("type", wintypes.DWORD),
            ("union", _INPUTUNION),
        ]

    flags = (
        mouseeventf_move
        | mouseeventf_absolute
        | mouseeventf_virtualdesk
        | mouseeventf_leftdown
        | mouseeventf_leftup
    )
    inp = INPUT(
        type=0,
        union=_INPUTUNION(
            mi=MOUSEINPUT(
                dx=norm_x,
                dy=norm_y,
                mouseData=0,
                dwFlags=flags,
                time=0,
                dwExtraInfo=None,
            )
        ),
    )

    send_input = user32.SendInput
    send_input.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    send_input.restype = wintypes.UINT
    sent = send_input(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    if sent != 1:
        raise ctypes.WinError(ctypes.get_last_error())


def _annotate_proof(
    model_image: Image.Image,
    results: list[TargetClickResult],
    mapper: Any,
    output_path: Path,
    title: str,
) -> None:
    """Draw crosshairs on the downscaled model image showing detected and mapped points."""
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    annotated = model_image.convert("RGB")
    draw = ImageDraw.Draw(annotated)

    for res in results:
        dx, dy = res.detected_model_px
        mx, my = mapper.screen_to_model(*res.mapped_screen)
        if mapper.mode == "normalized_1000":
            px = (mx / 1000.0) * annotated.width
            py = (my / 1000.0) * annotated.height
        else:
            px, py = mx, my

        # White outer ring at detected centroid, cyan cross at mapped click point
        draw.ellipse((dx - 6, dy - 6, dx + 6, dy + 6), outline=(255, 255, 255), width=2)
        draw.line((px - 8, py, px + 8, py), fill=(0, 255, 255), width=1)
        draw.line((px, py - 8, px, py + 8), fill=(0, 255, 255), width=1)
        draw.text(
            (min(annotated.width - 130, max(4, int(dx) + 8)), max(4, int(dy) - 10)),
            f"{res.label}: {res.error_capture_px:.2f}px",
            fill=(255, 255, 255),
        )

    draw.rectangle((4, 4, min(annotated.width - 4, 620), 26), fill=(0, 0, 0))
    draw.text((8, 8), title, fill=(255, 255, 255))
    annotated.save(output_path, format="PNG")


def _print_results_table(results: list[TargetClickResult]) -> None:
    """Print an accuracy summary table for all tested targets."""
    header = (
        f"{'Layout':<13} {'Mode':<16} {'Target':<13} {'True Screen':<18} "
        f"{'Mapped Screen':<15} {'Observed':<18} {'Err(scr)':>9} {'Err(cap)':>9}"
    )
    print(header)
    print("-" * len(header))
    for r in results:
        true_s = f"({r.true_screen_x:.1f}, {r.true_screen_y:.1f})"
        map_s = f"({r.mapped_screen[0]}, {r.mapped_screen[1]})"
        obs_s = f"({r.observed_screen[0]:.1f}, {r.observed_screen[1]:.1f})"
        print(
            f"{r.layout:<13} {r.mode:<16} {r.label:<13} {true_s:<18} "
            f"{map_s:<15} {obs_s:<18} {r.error_screen_px:>8.2f}px {r.error_capture_px:>8.2f}px"
        )


def run_live() -> int:
    """Run live Windows Tkinter + ScreenCapture + SendInput target accuracy verification."""
    dpi_ok = enable_dpi_awareness()
    if sys.platform == "win32":
        desktop = get_current_desktop_name()
        if (desktop or "").lower() != "default":
            print(
                f"Live verification blocked: current thread desktop is {desktop!r}, not 'Default'.\n"
                "Windows denies cross-desktop BitBlt (WinError 5) inside sandboxed terminals.\n"
                "Run `d:\\t\\.venv\\Scripts\\python.exe d:\\t\\tests\\verify_phase1_targets.py --live` "
                "from a normal interactive Windows terminal, or run with `--synthetic`."
            )
            return 2

    import tkinter as tk

    assert dpi_ok or sys.platform != "win32"

    win_w, win_h = 800, 600
    half = TARGET_SIZE_PX // 2
    canvas_centers = {
        "top-left": (80, 80),
        "top-right": (win_w - 80, 80),
        "center": (win_w // 2, win_h // 2),
        "bottom-left": (80, win_h - 80),
        "bottom-right": (win_w - 80, win_h - 80),
    }

    root = tk.Tk()
    try:
        root.title("agy_phase1_live_target_verification")
        root.attributes("-topmost", True)

        screen_w = root.winfo_screenwidth()
        screen_h = root.winfo_screenheight()
        win_x = max(0, (screen_w - win_w) // 2)
        win_y = max(0, (screen_h - win_h) // 2)
        root.geometry(f"{win_w}x{win_h}+{win_x}+{win_y}")

        canvas = tk.Canvas(root, width=win_w, height=win_h, bg=CANVAS_BG_HEX, highlightthickness=0)
        canvas.pack(fill="both", expand=True)

        for label, color_hex, _rgb in TARGETS:
            cx, cy = canvas_centers[label]
            canvas.create_rectangle(
                cx - half,
                cy - half,
                cx + half,
                cy + half,
                fill=color_hex,
                outline="",
            )

        clicks: list[tuple[int, int]] = []
        canvas.bind("<Button-1>", lambda evt: clicks.append((int(evt.x), int(evt.y))))

        root.update_idletasks()
        root.update()
        time.sleep(0.25)
        root.update()

        canvas_origin_x = canvas.winfo_rootx()
        canvas_origin_y = canvas.winfo_rooty()

        all_results: list[TargetClickResult] = []
        last_model_img: Image.Image | None = None
        last_mapper: Any = None
        last_mode_results: list[TargetClickResult] = []

        for mode in ("normalized_1000", "pixels"):
            capturer = ScreenCapture(
                coordinate_mode=mode,  # type: ignore[arg-type]
                max_long_edge=1280,
                always_exclude_processes=(),
            )
            windows = list_visible_windows()
            non_test_hwnds = {w.hwnd for w in windows if w.pid != os.getpid()}
            result = capturer.capture(
                excluded_hwnds=non_test_hwnds,
                include_always_excluded=False,
                windows=windows,
            )
            model_img = Image.open(BytesIO(result.image_bytes)).convert("RGB")
            mode_results: list[TargetClickResult] = []

            for label, color_hex, rgb in TARGETS:
                target_cx, target_cy = canvas_centers[label]
                true_sx = canvas_origin_x + target_cx
                true_sy = canvas_origin_y + target_cy

                det_x, det_y = _detect_color_centroid(model_img, rgb)
                mx, my = _model_px_to_model_coords(
                    det_x,
                    det_y,
                    model_img.width,
                    model_img.height,
                    mode,  # type: ignore[arg-type]
                )
                sx, sy = result.mapper.model_to_screen(mx, my)

                clicks.clear()
                _send_win32_left_click(sx, sy)
                deadline = time.monotonic() + 1.0
                while not clicks and time.monotonic() < deadline:
                    root.update()
                    time.sleep(0.01)

                if not clicks:
                    raise AssertionError(
                        f"Click at ({sx}, {sy}) for {label} ({mode}) was not received by Tkinter"
                    )

                recv_x, recv_y = clicks[-1]
                err = math.hypot(recv_x - target_cx, recv_y - target_cy)
                assert err <= MAX_ALLOWED_ERROR_PX, (
                    f"{mode} target {label} error {err:.2f}px > {MAX_ALLOWED_ERROR_PX}px"
                )

                rec = TargetClickResult(
                    layout="live",
                    mode=mode,  # type: ignore[arg-type]
                    label=label,
                    color_hex=color_hex,
                    true_screen_x=float(true_sx),
                    true_screen_y=float(true_sy),
                    detected_model_px=(det_x, det_y),
                    model_coords=(mx, my),
                    mapped_screen=(sx, sy),
                    observed_screen=(float(canvas_origin_x + recv_x), float(canvas_origin_y + recv_y)),
                    error_screen_px=err,
                    error_capture_px=err,
                )
                mode_results.append(rec)
                all_results.append(rec)

            last_model_img = model_img
            last_mapper = result.mapper
            last_mode_results = mode_results

        assert last_model_img is not None and last_mapper is not None
        proof_path = ARTIFACTS_DIR / "phase1_target_proof_live.png"
        _annotate_proof(
            last_model_img,
            last_mode_results,
            last_mapper,
            proof_path,
            "Phase 1 Live Target Proof",
        )
        _print_results_table(all_results)
        print(f"\nSaved live proof image: {proof_path}")
        return 0
    finally:
        root.destroy()


def _render_synthetic_layout(
    geometry: DisplayGeometry,
    target_capture_centers: dict[str, tuple[int, int]],
) -> Image.Image:
    """Render a native-resolution synthetic test screen with 5 saturated 24x24 squares."""
    img = Image.new("RGB", (geometry.capture_width, geometry.capture_height), CANVAS_BG_RGB)
    draw = ImageDraw.Draw(img)

    # Scale target square size with dpi_scale so physical visual size remains >=24px.
    box_size = int(round(TARGET_SIZE_PX * geometry.dpi_scale))
    half = box_size // 2

    for label, _hex, rgb in TARGETS:
        cx, cy = target_capture_centers[label]
        draw.rectangle(
            (cx - half, cy - half, cx + box_size - half - 1, cy + box_size - half - 1),
            fill=rgb,
        )
    return img


def run_synthetic() -> int:
    """Run synthetic end-to-end ScreenCapture + centroid + CoordinateMapper verification."""
    layouts: list[tuple[str, DisplayGeometry, dict[str, tuple[int, int]], WindowRect, Path]] = [
        (
            "1x_win_125",
            DisplayGeometry(
                origin_x=0,
                origin_y=0,
                capture_width=1920,
                capture_height=1080,
                dpi_scale=1.0,
                display_dpi_scale=1.25,
            ),
            {
                "top-left": (640, 320),
                "top-right": (1280, 320),
                "center": (960, 540),
                "bottom-left": (640, 760),
                "bottom-right": (1280, 760),
            },
            WindowRect(101, 1001, "agy.exe", "Agent", 20, 20, 260, 180, z_order=0),
            ARTIFACTS_DIR / "phase1_target_proof_1x.png",
        ),
        (
            "2x_retina",
            DisplayGeometry(
                origin_x=0,
                origin_y=0,
                capture_width=2880,
                capture_height=1800,
                dpi_scale=2.0,
                display_dpi_scale=2.0,
            ),
            {
                "top-left": (480, 300),
                "top-right": (2400, 300),
                "center": (1440, 900),
                "bottom-left": (480, 1500),
                "bottom-right": (2400, 1500),
            },
            WindowRect(102, 1002, "agy.exe", "Agent", 20, 20, 180, 120, z_order=0),
            ARTIFACTS_DIR / "phase1_target_proof_2x.png",
        ),
        (
            "multimonitor",
            DisplayGeometry(
                origin_x=-1920,
                origin_y=-200,
                capture_width=3840,
                capture_height=1280,
                dpi_scale=1.0,
                display_dpi_scale=1.0,
            ),
            {
                "top-left": (320, 220),       # screen (-1600, 20) on left monitor
                "top-right": (3520, 220),     # screen (1600, 20) on right monitor
                "center": (1920, 640),        # screen (0, 440) at monitor seam
                "bottom-left": (320, 1060),   # screen (-1600, 860) on left monitor
                "bottom-right": (3520, 1060), # screen (1600, 860) on right monitor
            },
            WindowRect(103, 1003, "agy.exe", "Agent", -1900, -180, -1650, -30, z_order=0),
            ARTIFACTS_DIR / "phase1_target_proof_multimonitor.png",
        ),
    ]

    all_results: list[TargetClickResult] = []
    saved_proofs: list[Path] = []

    for layout_name, geom, cap_centers, excluded_win, proof_path in layouts:
        native_img = _render_synthetic_layout(geom, cap_centers)
        fake_sct = _SyntheticMSS(
            monitor={
                "left": geom.origin_x,
                "top": geom.origin_y,
                "width": geom.capture_width,
                "height": geom.capture_height,
            },
            image=native_img,
        )

        last_model_img: Image.Image | None = None
        last_mapper: Any = None
        last_mode_results: list[TargetClickResult] = []

        for mode in ("normalized_1000", "pixels"):
            capturer = ScreenCapture(
                coordinate_mode=mode,  # type: ignore[arg-type]
                max_long_edge=1280,
                image_format="PNG",
                always_exclude_processes=("agy.exe",),
            )
            # Supply simulated OS geometry (including Retina dpi_scale=2.0) to ScreenCapture.
            capturer.get_geometry = lambda monitor_index=None, sct=None, g=geom: g  # type: ignore[method-assign]

            result = capturer.capture(
                include_always_excluded=True,
                windows=[excluded_win],
                sct=fake_sct,
            )
            assert result.excluded_window_count == 1
            model_img = Image.open(BytesIO(result.image_bytes)).convert("RGB")
            assert max(model_img.size) <= 1280

            mode_results: list[TargetClickResult] = []
            for label, color_hex, rgb in TARGETS:
                true_cap_x, true_cap_y = cap_centers[label]
                true_sx = geom.origin_x + (true_cap_x / geom.dpi_scale)
                true_sy = geom.origin_y + (true_cap_y / geom.dpi_scale)

                det_x, det_y = _detect_color_centroid(model_img, rgb)
                mx, my = _model_px_to_model_coords(
                    det_x,
                    det_y,
                    model_img.width,
                    model_img.height,
                    mode,  # type: ignore[arg-type]
                )
                sx, sy = result.mapper.model_to_screen(mx, my)

                mapped_cap_x = (sx - geom.origin_x) * geom.dpi_scale
                mapped_cap_y = (sy - geom.origin_y) * geom.dpi_scale

                err_screen = math.hypot(sx - true_sx, sy - true_sy)
                err_capture = math.hypot(mapped_cap_x - true_cap_x, mapped_cap_y - true_cap_y)

                assert err_screen <= MAX_ALLOWED_ERROR_PX, (
                    f"{layout_name}/{mode} {label} screen error {err_screen:.2f}px > {MAX_ALLOWED_ERROR_PX}px"
                )
                assert err_capture <= MAX_ALLOWED_ERROR_PX, (
                    f"{layout_name}/{mode} {label} capture error {err_capture:.2f}px > {MAX_ALLOWED_ERROR_PX}px"
                )

                rec = TargetClickResult(
                    layout=layout_name,
                    mode=mode,  # type: ignore[arg-type]
                    label=label,
                    color_hex=color_hex,
                    true_screen_x=true_sx,
                    true_screen_y=true_sy,
                    detected_model_px=(det_x, det_y),
                    model_coords=(mx, my),
                    mapped_screen=(sx, sy),
                    observed_screen=(float(sx), float(sy)),
                    error_screen_px=err_screen,
                    error_capture_px=err_capture,
                )
                mode_results.append(rec)
                all_results.append(rec)

            last_model_img = model_img
            last_mapper = result.mapper
            last_mode_results = mode_results

        assert last_model_img is not None and last_mapper is not None
        _annotate_proof(
            last_model_img,
            last_mode_results,
            last_mapper,
            proof_path,
            f"Phase 1 Synthetic Proof: {layout_name} ({geom.capture_width}x{geom.capture_height}, dpi={geom.dpi_scale})",
        )
        saved_proofs.append(proof_path)

    _print_results_table(all_results)
    print("\nSaved synthetic proof images:")
    for path in saved_proofs:
        print(f"- {path}")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--live",
        action="store_true",
        help="Run live Tkinter + ScreenCapture + Win32 SendInput verification (default)",
    )
    group.add_argument(
        "--synthetic",
        action="store_true",
        help="Run synthetic end-to-end ScreenCapture + centroid + CoordinateMapper verification",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.synthetic:
        return run_synthetic()
    return run_live()


if __name__ == "__main__":
    raise SystemExit(main())
