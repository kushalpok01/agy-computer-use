"""Unit and live smoke tests for agy_computer_use.capture."""

from __future__ import annotations

from io import BytesIO
import sys
from types import SimpleNamespace

from PIL import Image
import pytest

from agy_computer_use.capture import (
    CaptureResult,
    ScreenCapture,
    WindowRect,
    apply_window_mask,
    compute_excluded_capture_rects,
    enable_dpi_awareness,
    get_current_desktop_name,
    list_visible_windows,
    subtract_rect,
)
from agy_computer_use.coords import CoordinateMapper, DisplayGeometry


class _FakeGrabResult:
    def __init__(self, image: Image.Image) -> None:
        rgba = image.convert("RGBA")
        r, g, b, a = rgba.split()
        bgra = Image.merge("RGBA", (b, g, r, a))
        self.size = image.size
        self.bgra = bgra.tobytes()


class _FakeMSS:
    def __init__(
        self,
        monitors: list[dict[str, int]],
        images: dict[int, Image.Image],
    ) -> None:
        self.monitors = monitors
        self._images = images

    def grab(self, monitor: dict[str, int]) -> _FakeGrabResult:
        for idx, mon in enumerate(self.monitors):
            if mon == monitor and idx in self._images:
                return _FakeGrabResult(self._images[idx])
        return _FakeGrabResult(self._images[0])


def _solid_image(width: int, height: int, color: tuple[int, int, int]) -> Image.Image:
    return Image.new("RGB", (width, height), color)


def test_enable_dpi_awareness_idempotent_and_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    if sys.platform == "win32":
        assert enable_dpi_awareness() is True
        assert enable_dpi_awareness() is True

    monkeypatch.setattr(sys, "platform", "linux")
    assert enable_dpi_awareness() is False
    assert list_visible_windows() == []


def test_subtract_rect_cases() -> None:
    # Disjoint
    assert subtract_rect((0, 0, 100, 100), (200, 200, 300, 300)) == [(0, 0, 100, 100)]
    # Fully covered
    assert subtract_rect((10, 10, 50, 50), (0, 0, 100, 100)) == []
    # Center hole -> 4 non-overlapping strips
    strips = subtract_rect((0, 0, 100, 100), (20, 30, 70, 80))
    assert strips == [
        (0, 0, 100, 30),
        (0, 80, 100, 100),
        (0, 30, 20, 80),
        (70, 30, 100, 80),
    ]
    total_area = sum((r - l) * (b - t) for l, t, r, b in strips)
    assert total_area == (100 * 100) - (50 * 50)


@pytest.mark.parametrize(
    ("origin_x", "origin_y", "cap_w", "cap_h", "dpi_scale", "expected_w", "expected_h"),
    [
        (0, 0, 1920, 1080, 1.0, 1280, 720),
        (0, 0, 2880, 1800, 2.0, 1280, 800),
        (-1920, -200, 3840, 1280, 1.0, 1280, 427),
    ],
)
@pytest.mark.parametrize("image_format", ["PNG", "JPEG"])
def test_mocked_capture_layouts_and_formats(
    monkeypatch: pytest.MonkeyPatch,
    origin_x: int,
    origin_y: int,
    cap_w: int,
    cap_h: int,
    dpi_scale: float,
    expected_w: int,
    expected_h: int,
    image_format: str,
) -> None:
    native_img = _solid_image(cap_w, cap_h, (40, 120, 200))
    fake_sct = _FakeMSS(
        monitors=[{"left": origin_x, "top": origin_y, "width": cap_w, "height": cap_h}],
        images={0: native_img},
    )

    capturer = ScreenCapture(
        coordinate_mode="normalized_1000",
        max_long_edge=1280,
        image_format=image_format,
        jpeg_quality=90,
        monitor_index=0,
    )
    if dpi_scale != 1.0:
        monkeypatch.setattr(
            capturer,
            "get_geometry",
            lambda monitor_index=None, sct=None: DisplayGeometry(
                origin_x=origin_x,
                origin_y=origin_y,
                capture_width=cap_w,
                capture_height=cap_h,
                dpi_scale=dpi_scale,
                display_dpi_scale=dpi_scale,
            ),
        )

    result = capturer.capture(sct=fake_sct)
    assert isinstance(result, CaptureResult)
    assert result.mime_type == ("image/png" if image_format == "PNG" else "image/jpeg")

    decoded = Image.open(BytesIO(result.image_bytes))
    assert decoded.format == image_format
    assert decoded.size == (expected_w, expected_h)
    assert max(decoded.size) <= 1280
    assert pytest.approx(decoded.width / decoded.height, rel=0.01) == cap_w / cap_h

    for key in (
        "scale",
        "width",
        "height",
        "timestamp",
        "coordinate_mode",
        "dpi_scale",
        "display_dpi_scale",
        "downscale_factor",
        "capture_width",
        "capture_height",
        "screen_width",
        "screen_height",
        "origin_x",
        "origin_y",
    ):
        assert key in result.metadata

    assert result.metadata["width"] == expected_w
    assert result.metadata["height"] == expected_h
    assert result.metadata["dpi_scale"] == dpi_scale
    assert result.metadata["origin_x"] == origin_x
    assert result.metadata["origin_y"] == origin_y


def test_z_order_occlusion_masking_approved_on_top() -> None:
    geom = DisplayGeometry(origin_x=0, origin_y=0, capture_width=1000, capture_height=800)
    mapper = CoordinateMapper(geom, mode="normalized_1000", max_long_edge=1280)

    # Background is green; approved window is red (topmost, z=0);
    # excluded window is blue (below approved, z=1) and extends around approved window.
    img = _solid_image(1000, 800, (0, 200, 0))
    img.paste((0, 0, 240), (100, 100, 600, 600))
    img.paste((240, 0, 0), (200, 200, 400, 400))

    windows = [
        WindowRect(1, 10, "notepad.exe", "Approved", 200, 200, 400, 400, z_order=0),
        WindowRect(2, 20, "agy.exe", "Excluded", 100, 100, 600, 600, z_order=1),
    ]

    rects = compute_excluded_capture_rects(windows, {2}, mapper)
    assert rects
    masked = apply_window_mask(img, rects)

    # Approved window center stays red (unmasked)
    assert masked.getpixel((300, 300)) == (240, 0, 0)
    # Excluded strips surrounding approved window are masked to (20, 20, 20)
    assert masked.getpixel((150, 150)) == (20, 20, 20)
    assert masked.getpixel((500, 500)) == (20, 20, 20)
    # Desktop outside excluded window remains green
    assert masked.getpixel((50, 50)) == (0, 200, 0)


def test_z_order_occlusion_masking_excluded_on_top() -> None:
    img = _solid_image(1000, 800, (0, 200, 0))
    img.paste((240, 0, 0), (100, 100, 600, 600))
    img.paste((0, 0, 240), (200, 200, 400, 400))

    windows = [
        WindowRect(2, 20, "AGY.EXE", "Excluded", 200, 200, 400, 400, z_order=0),
        WindowRect(1, 10, "notepad.exe", "Approved", 100, 100, 600, 600, z_order=1),
    ]
    fake_sct = _FakeMSS(
        monitors=[{"left": 0, "top": 0, "width": 1000, "height": 800}],
        images={0: img},
    )
    capturer = ScreenCapture(
        coordinate_mode="pixels",
        max_long_edge=1280,
        always_exclude_processes=("agy.exe",),
    )

    result = capturer.capture(windows=windows, sct=fake_sct)
    decoded = Image.open(BytesIO(result.image_bytes))
    assert result.excluded_window_count == 1
    assert decoded.getpixel((300, 300)) == (20, 20, 20)
    assert decoded.getpixel((150, 150)) == (240, 0, 0)

    # include_always_excluded=False leaves excluded process unmasked
    unmasked_result = capturer.capture(
        include_always_excluded=False,
        windows=windows,
        sct=fake_sct,
    )
    unmasked = Image.open(BytesIO(unmasked_result.image_bytes))
    assert unmasked_result.excluded_window_count == 0
    assert unmasked.getpixel((300, 300)) == (0, 0, 240)


def test_z_order_negative_origin_multimonitor_masking() -> None:
    # Virtual screen starts at (-1920, -200), size 3840x1280
    img = _solid_image(3840, 1280, (10, 100, 10))
    # Window on left monitor (-1500, 0) to (-500, 600) -> capture coords (420, 200, 1420, 800)
    windows = [
        WindowRect(9, 99, "cmd.exe", "Terminal", -1500, 0, -500, 600, z_order=0),
    ]
    fake_sct = _FakeMSS(
        monitors=[{"left": -1920, "top": -200, "width": 3840, "height": 1280}],
        images={0: img},
    )
    capturer = ScreenCapture(
        coordinate_mode="normalized_1000",
        max_long_edge=1280,
        always_exclude_processes=("cmd.exe",),
    )
    result = capturer.capture(windows=windows, sct=fake_sct)
    decoded = Image.open(BytesIO(result.image_bytes))
    # Center of excluded window in model coords: (-1000, 300) -> capture (920, 500) -> model (~307, ~167)
    mx, my = result.mapper.screen_to_model(-1000, 300)
    px = round(mx / 1000.0 * decoded.width)
    py = round(my / 1000.0 * decoded.height)
    assert decoded.getpixel((px, py)) == (20, 20, 20)
    assert result.excluded_window_count == 1


def test_zoom_high_res_crop_accuracy() -> None:
    # 2560x1440 native capture has 2x downscale to 1280x720 in normal capture.
    # Place a 200x200 high-res checkerboard/stripe inside [640..840, 360..560].
    img = _solid_image(2560, 1440, (30, 30, 30))
    for x in range(640, 840):
        color = (255, 0, 0) if (x % 2 == 0) else (0, 255, 0)
        for y in range(360, 560):
            img.putpixel((x, y), color)

    fake_sct = _FakeMSS(
        monitors=[{"left": 0, "top": 0, "width": 2560, "height": 1440}],
        images={0: img},
    )
    capturer = ScreenCapture(coordinate_mode="normalized_1000", max_long_edge=1280)

    # Normalized box [250, 250] to [328.125, 388.889] covers (640, 360, 840, 560)
    result = capturer.zoom(250.0, 250.0, 328.125, 388.889, sct=fake_sct)
    zoomed = Image.open(BytesIO(result.image_bytes))

    # Because crop is 200x200 <= 1280, zoom() must preserve native 1:1 pixel detail!
    assert zoomed.size == (200, 200)
    assert zoomed.getpixel((0, 0)) == (255, 0, 0)
    assert zoomed.getpixel((1, 0)) == (0, 255, 0)

    for key in (
        "scale",
        "width",
        "height",
        "timestamp",
        "crop_box_model",
        "crop_box_capture",
        "coordinate_mode",
    ):
        assert key in result.metadata
    assert result.metadata["width"] == 200
    assert result.metadata["height"] == 200
    assert result.metadata["scale"] == pytest.approx(1.0)
    assert "full_screen_scale" in result.metadata
    assert result.metadata["crop_box_capture"] == [640, 360, 840, 560]


@pytest.mark.skipif(sys.platform != "win32", reason="Live Windows enumeration test")
def test_live_windows_enumerate_tk_window() -> None:
    import os
    import tkinter as tk

    assert enable_dpi_awareness() is True
    root = tk.Tk()
    try:
        root.title("agy_capture_test_window")
        root.geometry("320x240+50+50")
        root.update()
        windows = list_visible_windows()
        matching = [
            w for w in windows if w.pid == os.getpid() and w.title == "agy_capture_test_window"
        ]
        assert len(matching) == 1
        win = matching[0]
        assert win.process_name.lower().endswith(".exe")
        assert win.right > win.left
        assert win.bottom > win.top
    finally:
        root.destroy()


@pytest.mark.skipif(sys.platform != "win32", reason="Live Windows capture smoke test")
def test_live_windows_capture_smoke() -> None:
    desktop = get_current_desktop_name()
    if desktop is not None and desktop.lower() != "default":
        pytest.skip(
            f"Live screen BitBlt blocked on non-interactive desktop {desktop!r}; "
            "run on interactive 'Default' desktop"
        )

    capturer = ScreenCapture(coordinate_mode="normalized_1000", max_long_edge=1280)
    result = capturer.capture()

    assert result.mime_type == "image/png"
    decoded = Image.open(BytesIO(result.image_bytes))
    assert decoded.format == "PNG"
    assert max(decoded.width, decoded.height) <= 1280
    assert result.metadata["width"] == decoded.width
    assert result.metadata["height"] == decoded.height
    assert result.metadata["scale"] > 0
    assert result.metadata["display_dpi_scale"] >= 1.0
    assert len(list_visible_windows()) > 0


def test_resolve_process_name_ttl_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    from agy_computer_use import capture as cap_mod

    now = [100.0]
    calls = 0

    class FakeProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def name(self) -> str:
            nonlocal calls
            calls += 1
            return "notepad.exe"

    monkeypatch.setattr(cap_mod.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(cap_mod.psutil, "Process", FakeProc)
    with cap_mod._PID_CACHE_LOCK:
        cap_mod._PID_NAME_CACHE.clear()

    assert cap_mod._resolve_process_name(4242) == "notepad.exe"
    assert cap_mod._resolve_process_name(4242) == "notepad.exe"
    assert calls == 1

    now[0] += cap_mod._PID_CACHE_TTL_SECONDS + 0.5
    assert cap_mod._resolve_process_name(4242) == "notepad.exe"
    assert calls == 2
