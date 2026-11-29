"""Unit tests for agy_computer_use.coords."""

from __future__ import annotations

import math

import pytest

from agy_computer_use.coords import (
    NORMALIZED_GRID_SIZE,
    CoordinateMapper,
    CoordinateMode,
    DisplayGeometry,
    compute_model_dimensions,
    get_active_mapper,
    model_to_screen,
    screen_to_model,
    set_active_mapper,
)


GEOMETRY_CASES = [
    pytest.param(
        DisplayGeometry(capture_width=1920, capture_height=1080, dpi_scale=1.0, display_dpi_scale=1.0),
        id="1x-1920x1080",
    ),
    pytest.param(
        DisplayGeometry(capture_width=1920, capture_height=1080, dpi_scale=1.0, display_dpi_scale=1.25),
        id="windows-1.25x-1920x1080",
    ),
    pytest.param(
        DisplayGeometry(capture_width=2880, capture_height=1800, dpi_scale=2.0, display_dpi_scale=2.0),
        id="macos-retina-2880x1800",
    ),
    pytest.param(
        DisplayGeometry(capture_width=3840, capture_height=2160, dpi_scale=2.0, display_dpi_scale=2.0),
        id="4k-2x-3840x2160",
    ),
    pytest.param(
        DisplayGeometry(
            origin_x=-1920,
            origin_y=-200,
            capture_width=3840,
            capture_height=1280,
            dpi_scale=1.0,
            display_dpi_scale=1.0,
        ),
        id="multimon-negative-origin-1x",
    ),
    pytest.param(
        DisplayGeometry(
            origin_x=-1440,
            origin_y=-300,
            capture_width=5760,
            capture_height=2160,
            dpi_scale=2.0,
            display_dpi_scale=2.0,
        ),
        id="multimon-negative-origin-2x",
    ),
]


def test_display_geometry_properties_and_validation() -> None:
    geom = DisplayGeometry(
        origin_x=-1920,
        origin_y=-200,
        capture_width=2880,
        capture_height=1800,
        dpi_scale=2.0,
        display_dpi_scale=2.0,
    )
    assert geom.screen_width == 1440.0
    assert geom.screen_height == 900.0

    with pytest.raises(Exception):
        geom.origin_x = 0  # type: ignore[misc]

    with pytest.raises(ValueError):
        DisplayGeometry(capture_width=0, capture_height=1080)
    with pytest.raises(ValueError):
        DisplayGeometry(capture_width=1920, capture_height=1080, dpi_scale=0.0)


def test_compute_model_dimensions() -> None:
    assert compute_model_dimensions(1280, 720, 1280) == (1280, 720)
    assert compute_model_dimensions(800, 600, 1280) == (800, 600)
    assert compute_model_dimensions(1920, 1080, 1280) == (1280, 720)
    assert compute_model_dimensions(1080, 1920, 1280) == (720, 1280)
    assert compute_model_dimensions(3840, 2160, 1280) == (1280, 720)
    assert compute_model_dimensions(10000, 1, 1280) == (1280, 1)

    with pytest.raises(ValueError):
        compute_model_dimensions(0, 100)
    with pytest.raises(ValueError):
        compute_model_dimensions(100, 100, 0)


def test_mapper_validation_and_properties() -> None:
    geom = DisplayGeometry(capture_width=2880, capture_height=1800, dpi_scale=2.0, display_dpi_scale=2.0)
    mapper = CoordinateMapper(geom, mode="normalized_1000", max_long_edge=1280)
    assert mapper.geometry == geom
    assert mapper.mode == "normalized_1000"
    assert mapper.max_long_edge == 1280
    assert mapper.model_width == 1280
    assert mapper.model_height == 800
    assert mapper.downscale_factor == pytest.approx(1280 / 2880)
    assert mapper.scale == pytest.approx(1280 / 1440.0)

    with pytest.raises(ValueError):
        CoordinateMapper(geom, mode="invalid")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        CoordinateMapper(geom, max_long_edge=0)


@pytest.mark.parametrize("geometry", GEOMETRY_CASES)
@pytest.mark.parametrize("mode", ["normalized_1000", "pixels"])
def test_screen_and_capture_round_trips(geometry: DisplayGeometry, mode: CoordinateMode) -> None:
    mapper = CoordinateMapper(geometry, mode=mode, max_long_edge=1280)

    fractions = [
        (0.0, 0.0),
        (0.1, 0.2),
        (0.25, 0.75),
        (0.5, 0.5),
        (0.85, 0.15),
        (0.99, 0.99),
    ]
    for fx, fy in fractions:
        if mode == "normalized_1000":
            mx = fx * NORMALIZED_GRID_SIZE
            my = fy * NORMALIZED_GRID_SIZE
        else:
            mx = min(fx * mapper.model_width, float(mapper.model_width - 1))
            my = min(fy * mapper.model_height, float(mapper.model_height - 1))

        # screen -> model -> screen
        sx, sy = mapper.model_to_screen(mx, my)
        rmx, rmy = mapper.screen_to_model(sx, sy)
        rsx, rsy = mapper.model_to_screen(rmx, rmy)
        assert math.hypot(rsx - sx, rsy - sy) <= 2.0

        # capture -> model -> capture
        cx, cy = mapper.model_to_capture(mx, my)
        cmx, cmy = mapper.capture_to_model(cx, cy)
        rcx, rcy = mapper.model_to_capture(cmx, cmy)
        assert math.hypot(rcx - cx, rcy - cy) <= 2.0

    # Direct physical/screen grid sweep round trip: screen -> model -> screen <= 2px
    sw = round(geometry.screen_width)
    sh = round(geometry.screen_height)
    for px_frac in (0.0, 0.2, 0.5, 0.8, 0.999):
        sx = geometry.origin_x + min(int(px_frac * sw), sw - 1)
        sy = geometry.origin_y + min(int(px_frac * sh), sh - 1)
        mx, my = mapper.screen_to_model(sx, sy)
        sx2, sy2 = mapper.model_to_screen(mx, my)
        assert abs(sx2 - sx) <= 2
        assert abs(sy2 - sy) <= 2


@pytest.mark.parametrize("mode", ["normalized_1000", "pixels"])
def test_out_of_bounds_clamping(mode: CoordinateMode) -> None:
    geom = DisplayGeometry(
        origin_x=-1920,
        origin_y=-200,
        capture_width=3840,
        capture_height=1280,
        dpi_scale=1.0,
    )
    mapper = CoordinateMapper(geom, mode=mode, max_long_edge=1280)

    assert mapper.model_to_screen(-500.0, -500.0) == (-1920, -200)
    assert mapper.model_to_screen(99999.0, 99999.0) == (1919, 1079)
    assert mapper.model_to_capture(-500.0, -500.0) == (0, 0)
    assert mapper.model_to_capture(99999.0, 99999.0) == (3839, 1279)

    assert mapper.screen_to_model(-9999, -9999) == (0.0, 0.0)
    assert mapper.capture_to_model(-9999, -9999) == (0.0, 0.0)

    expected_max_x = 1000.0 if mode == "normalized_1000" else float(mapper.model_width - 1)
    expected_max_y = 1000.0 if mode == "normalized_1000" else float(mapper.model_height - 1)
    assert mapper.screen_to_model(99999, 99999) == (expected_max_x, expected_max_y)
    assert mapper.capture_to_model(99999, 99999) == (expected_max_x, expected_max_y)


def test_model_box_to_capture_box() -> None:
    geom = DisplayGeometry(capture_width=1920, capture_height=1080)
    mapper = CoordinateMapper(geom, mode="normalized_1000", max_long_edge=1280)

    # Reversed coordinates get sorted.
    left, top, right, bottom = mapper.model_box_to_capture_box(500, 500, 250, 250)
    assert (left, top, right, bottom) == (480, 270, 960, 540)

    # Degenerate zero-size box expands to at least 1x1 within bounds.
    left, top, right, bottom = mapper.model_box_to_capture_box(1000, 1000, 1000, 1000)
    assert (left, top, right, bottom) == (1919, 1079, 1920, 1080)


def test_screen_rect_to_capture_rect() -> None:
    # Negative origin 1x
    geom_1x = DisplayGeometry(origin_x=-1920, origin_y=-200, capture_width=3840, capture_height=1280)
    mapper_1x = CoordinateMapper(geom_1x)
    assert mapper_1x.screen_rect_to_capture_rect(-2000, -300, -1800, 100) == (0, 0, 120, 300)
    assert mapper_1x.screen_rect_to_capture_rect(-2500, 0, -1920, 500) is None
    assert mapper_1x.screen_rect_to_capture_rect(100, 100, 100, 200) is None
    assert mapper_1x.screen_rect_to_capture_rect(2000, 0, 2200, 200) is None

    # 2x Retina
    geom_2x = DisplayGeometry(capture_width=2880, capture_height=1800, dpi_scale=2.0)
    mapper_2x = CoordinateMapper(geom_2x)
    assert mapper_2x.screen_rect_to_capture_rect(100, 50, 500, 450) == (200, 100, 1000, 900)


def test_zoom_dimensions_and_metadata() -> None:
    geom = DisplayGeometry(
        origin_x=-1920,
        origin_y=0,
        capture_width=3840,
        capture_height=2160,
        dpi_scale=2.0,
        display_dpi_scale=2.0,
    )
    mapper = CoordinateMapper(geom, mode="pixels", max_long_edge=1280)

    assert mapper.zoom_dimensions(600, 400) == (600, 400)
    assert mapper.zoom_dimensions(2560, 1440) == (1280, 720)

    meta = mapper.metadata(timestamp="2026-01-01T00:00:00+00:00")
    assert meta == {
        "scale": pytest.approx(1280 / 1920.0),
        "width": 1280,
        "height": 720,
        "timestamp": "2026-01-01T00:00:00+00:00",
        "coordinate_mode": "pixels",
        "dpi_scale": 2.0,
        "display_dpi_scale": 2.0,
        "downscale_factor": pytest.approx(1280 / 3840.0),
        "capture_width": 3840,
        "capture_height": 2160,
        "screen_width": 1920.0,
        "screen_height": 1080.0,
        "origin_x": -1920,
        "origin_y": 0,
    }

    auto_meta = mapper.metadata()
    assert isinstance(auto_meta["timestamp"], str)
    assert "T" in auto_meta["timestamp"]


def test_zoom_metadata_1x_and_2x_retina() -> None:
    # 1x (e.g. DPI-aware Windows 1920x1080)
    geom_1x = DisplayGeometry(capture_width=1920, capture_height=1080, dpi_scale=1.0, display_dpi_scale=1.25)
    mapper_1x = CoordinateMapper(geom_1x, mode="normalized_1000", max_long_edge=1280)
    crop_1x = mapper_1x.model_box_to_capture_box(250, 250, 750, 750)  # (480, 270, 1440, 810) -> 960x540
    zw_1x, zh_1x = mapper_1x.zoom_dimensions(crop_1x[2] - crop_1x[0], crop_1x[3] - crop_1x[1])
    zmeta_1x = mapper_1x.zoom_metadata(
        crop_box=crop_1x,
        zoomed_width=zw_1x,
        zoomed_height=zh_1x,
        crop_box_model=[250.0, 250.0, 750.0, 750.0],
        timestamp="2026-01-01T00:00:00+00:00",
    )
    assert zmeta_1x["width"] == 960
    assert zmeta_1x["height"] == 540
    assert zmeta_1x["scale"] == pytest.approx(1.0)
    assert zmeta_1x["full_screen_scale"] == pytest.approx(1280 / 1920.0)
    assert zmeta_1x["crop_box_capture"] == [480, 270, 1440, 810]
    assert zmeta_1x["crop_box_model"] == [250.0, 250.0, 750.0, 750.0]
    assert zmeta_1x["timestamp"] == "2026-01-01T00:00:00+00:00"

    # 2x Retina (2880x1800 capture, 1440x900 screen)
    geom_2x = DisplayGeometry(capture_width=2880, capture_height=1800, dpi_scale=2.0, display_dpi_scale=2.0)
    mapper_2x = CoordinateMapper(geom_2x, mode="pixels", max_long_edge=1280)
    crop_2x = (200, 100, 2200, 1100)  # 2000x1000 capture -> 1000x500 screen; zoomed to 1280x640
    zw_2x, zh_2x = mapper_2x.zoom_dimensions(2000, 1000)
    assert (zw_2x, zh_2x) == (1280, 640)
    zmeta_2x = mapper_2x.zoom_metadata(crop_box=crop_2x, zoomed_width=zw_2x, zoomed_height=zh_2x)
    assert zmeta_2x["width"] == 1280
    assert zmeta_2x["height"] == 640
    assert zmeta_2x["scale"] == pytest.approx(1280 / 1000.0)
    assert zmeta_2x["full_screen_scale"] == pytest.approx(1280 / 1440.0)
    assert zmeta_2x["crop_box_capture"] == [200, 100, 2200, 1100]
    assert "crop_box_model" not in zmeta_2x


def test_module_level_convenience_api() -> None:
    geom = DisplayGeometry(capture_width=1920, capture_height=1080)
    mapper = CoordinateMapper(geom, mode="normalized_1000")

    set_active_mapper(None)
    with pytest.raises(RuntimeError):
        get_active_mapper()

    # Explicit mapper works even without active mapper.
    assert model_to_screen(500, 500, mapper=mapper) == (960, 540)
    assert screen_to_model(960, 540, mapper=mapper) == (500.0, 500.0)

    try:
        set_active_mapper(mapper)
        assert get_active_mapper() is mapper
        assert model_to_screen(500, 500) == (960, 540)
        assert screen_to_model(960, 540) == (500.0, 500.0)
    finally:
        set_active_mapper(None)
