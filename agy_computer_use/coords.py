"""Single source of truth for display geometry and coordinate conversions."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

CoordinateMode = Literal["normalized_1000", "pixels"]
NORMALIZED_GRID_SIZE: float = 1000.0


class DisplayGeometry(BaseModel):
    """Immutable geometry describing the captured region and OS coordinate space."""

    model_config = ConfigDict(frozen=True)

    origin_x: int = 0
    origin_y: int = 0
    capture_width: int = Field(gt=0)
    capture_height: int = Field(gt=0)
    dpi_scale: float = Field(default=1.0, gt=0)
    display_dpi_scale: float = Field(default=1.0, gt=0)

    @property
    def screen_width(self) -> float:
        """Width of the captured region in OS input coordinate units."""
        return self.capture_width / self.dpi_scale

    @property
    def screen_height(self) -> float:
        """Height of the captured region in OS input coordinate units."""
        return self.capture_height / self.dpi_scale


def compute_model_dimensions(
    capture_width: int,
    capture_height: int,
    max_long_edge: int = 1280,
) -> tuple[int, int]:
    """Compute aspect-preserving model image dimensions bounded by ``max_long_edge``."""
    if capture_width <= 0 or capture_height <= 0:
        raise ValueError("capture_width and capture_height must be positive")
    if max_long_edge <= 0:
        raise ValueError("max_long_edge must be positive")

    long_edge = max(capture_width, capture_height)
    if long_edge <= max_long_edge:
        return capture_width, capture_height

    if capture_width >= capture_height:
        model_width = max_long_edge
        model_height = max(1, round(capture_height * (max_long_edge / capture_width)))
    else:
        model_height = max_long_edge
        model_width = max(1, round(capture_width * (max_long_edge / capture_height)))
    return model_width, model_height


class CoordinateMapper:
    """Bidirectional mapper across model, OS screen, and native capture spaces."""

    def __init__(
        self,
        geometry: DisplayGeometry,
        mode: CoordinateMode = "normalized_1000",
        max_long_edge: int = 1280,
    ) -> None:
        if mode not in ("normalized_1000", "pixels"):
            raise ValueError(f"Unsupported coordinate mode: {mode!r}")
        if max_long_edge <= 0:
            raise ValueError("max_long_edge must be positive")

        self._geometry = geometry
        self._mode: CoordinateMode = mode
        self._max_long_edge = max_long_edge
        self._model_width, self._model_height = compute_model_dimensions(
            geometry.capture_width,
            geometry.capture_height,
            max_long_edge,
        )

    @property
    def geometry(self) -> DisplayGeometry:
        """Underlying display geometry."""
        return self._geometry

    @property
    def mode(self) -> CoordinateMode:
        """Coordinate mode used for model-space inputs and outputs."""
        return self._mode

    @property
    def max_long_edge(self) -> int:
        """Maximum long-edge pixel limit for downscaled model images."""
        return self._max_long_edge

    @property
    def model_width(self) -> int:
        """Width of the model-facing image in pixels."""
        return self._model_width

    @property
    def model_height(self) -> int:
        """Height of the model-facing image in pixels."""
        return self._model_height

    @property
    def downscale_factor(self) -> float:
        """Ratio of model image width to native capture pixel width."""
        return self._model_width / self._geometry.capture_width

    @property
    def scale(self) -> float:
        """Ratio of model image width to OS screen width."""
        return self._model_width / self._geometry.screen_width

    def _model_denominators(self) -> tuple[float, float]:
        if self._mode == "normalized_1000":
            return NORMALIZED_GRID_SIZE, NORMALIZED_GRID_SIZE
        return float(self._model_width), float(self._model_height)

    def _model_to_fraction(self, x: float, y: float) -> tuple[float, float]:
        denom_x, denom_y = self._model_denominators()
        fx = min(max(float(x) / denom_x, 0.0), 1.0)
        fy = min(max(float(y) / denom_y, 0.0), 1.0)
        return fx, fy

    def _fraction_to_model(self, fx: float, fy: float) -> tuple[float, float]:
        denom_x, denom_y = self._model_denominators()
        if self._mode == "normalized_1000":
            max_x = NORMALIZED_GRID_SIZE
            max_y = NORMALIZED_GRID_SIZE
        else:
            max_x = float(self._model_width - 1)
            max_y = float(self._model_height - 1)

        mx = min(max(round(fx * denom_x, 3), 0.0), max_x)
        my = min(max(round(fy * denom_y, 3), 0.0), max_y)
        # Normalize -0.0 to 0.0 for deterministic comparisons.
        return (0.0 if mx == 0.0 else mx), (0.0 if my == 0.0 else my)

    def model_to_screen(self, x: float, y: float) -> tuple[int, int]:
        """Map model coordinates to clamped OS screen-space integer coordinates."""
        fx, fy = self._model_to_fraction(x, y)
        g = self._geometry
        sx = g.origin_x + round(fx * g.screen_width)
        sy = g.origin_y + round(fy * g.screen_height)

        max_sx = g.origin_x + max(1, round(g.screen_width)) - 1
        max_sy = g.origin_y + max(1, round(g.screen_height)) - 1
        sx = min(max(sx, g.origin_x), max_sx)
        sy = min(max(sy, g.origin_y), max_sy)
        return sx, sy

    def screen_to_model(self, x: float, y: float) -> tuple[float, float]:
        """Map OS screen-space coordinates back to model coordinates."""
        g = self._geometry
        fx = (float(x) - g.origin_x) / g.screen_width
        fy = (float(y) - g.origin_y) / g.screen_height
        return self._fraction_to_model(fx, fy)

    def model_to_capture(self, x: float, y: float) -> tuple[int, int]:
        """Map model coordinates to native capture pixel indices."""
        fx, fy = self._model_to_fraction(x, y)
        g = self._geometry
        cx = round(fx * g.capture_width)
        cy = round(fy * g.capture_height)
        cx = min(max(cx, 0), g.capture_width - 1)
        cy = min(max(cy, 0), g.capture_height - 1)
        return cx, cy

    def capture_to_model(self, x: float, y: float) -> tuple[float, float]:
        """Map native capture pixel coordinates back to model coordinates."""
        g = self._geometry
        fx = float(x) / g.capture_width
        fy = float(y) / g.capture_height
        return self._fraction_to_model(fx, fy)

    def model_box_to_capture_box(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
    ) -> tuple[int, int, int, int]:
        """Map a model-space box to a valid Pillow crop box in native capture pixels."""
        cx1, cy1 = self.model_to_capture(x1, y1)
        cx2, cy2 = self.model_to_capture(x2, y2)

        left = min(cx1, cx2)
        top = min(cy1, cy2)
        right = max(cx1, cx2)
        bottom = max(cy1, cy2)

        g = self._geometry
        left = min(max(left, 0), g.capture_width - 1)
        top = min(max(top, 0), g.capture_height - 1)
        right = min(max(right, left + 1), g.capture_width)
        bottom = min(max(bottom, top + 1), g.capture_height)
        return left, top, right, bottom

    def screen_rect_to_capture_rect(
        self,
        left: int,
        top: int,
        right: int,
        bottom: int,
    ) -> tuple[int, int, int, int] | None:
        """Translate an OS screen-space rect to native capture coords, or None if disjoint."""
        if right <= left or bottom <= top:
            return None

        g = self._geometry
        cx1 = round((left - g.origin_x) * g.dpi_scale)
        cy1 = round((top - g.origin_y) * g.dpi_scale)
        cx2 = round((right - g.origin_x) * g.dpi_scale)
        cy2 = round((bottom - g.origin_y) * g.dpi_scale)

        cx1 = min(max(cx1, 0), g.capture_width)
        cy1 = min(max(cy1, 0), g.capture_height)
        cx2 = min(max(cx2, 0), g.capture_width)
        cy2 = min(max(cy2, 0), g.capture_height)

        if cx2 <= cx1 or cy2 <= cy1:
            return None
        return cx1, cy1, cx2, cy2

    def zoom_dimensions(self, crop_width: int, crop_height: int) -> tuple[int, int]:
        """Compute target output dimensions for a zoomed crop region."""
        return compute_model_dimensions(crop_width, crop_height, self._max_long_edge)

    def metadata(self, timestamp: str | None = None) -> dict[str, Any]:
        """Return structured screenshot and coordinate-mapping metadata."""
        g = self._geometry
        ts = timestamp if timestamp is not None else datetime.now(timezone.utc).isoformat()
        return {
            "scale": self.scale,
            "width": self._model_width,
            "height": self._model_height,
            "timestamp": ts,
            "coordinate_mode": self._mode,
            "dpi_scale": g.dpi_scale,
            "display_dpi_scale": g.display_dpi_scale,
            "downscale_factor": self.downscale_factor,
            "capture_width": g.capture_width,
            "capture_height": g.capture_height,
            "screen_width": g.screen_width,
            "screen_height": g.screen_height,
            "origin_x": g.origin_x,
            "origin_y": g.origin_y,
        }

    def zoom_metadata(
        self,
        crop_box: tuple[int, int, int, int],
        zoomed_width: int,
        zoomed_height: int,
        crop_box_model: list[float] | None = None,
        timestamp: str | None = None,
    ) -> dict[str, Any]:
        """Return metadata for a zoomed crop image."""
        crop_capture_width = crop_box[2] - crop_box[0]
        if crop_capture_width <= 0:
            raise ValueError("crop_box must have positive width")
        crop_screen_width = crop_capture_width / self._geometry.dpi_scale
        meta = self.metadata(timestamp)
        meta.update(
            {
                "width": zoomed_width,
                "height": zoomed_height,
                "scale": zoomed_width / crop_screen_width,
                "full_screen_scale": self.scale,
                "crop_box_capture": list(crop_box),
            }
        )
        if crop_box_model is not None:
            meta["crop_box_model"] = crop_box_model
        return meta


_active_mapper: CoordinateMapper | None = None


def set_active_mapper(mapper: CoordinateMapper | None) -> None:
    """Set the module-level active ``CoordinateMapper`` instance."""
    global _active_mapper
    _active_mapper = mapper


def get_active_mapper() -> CoordinateMapper:
    """Return the active ``CoordinateMapper`` or raise ``RuntimeError`` if unset."""
    if _active_mapper is None:
        raise RuntimeError("No active CoordinateMapper has been set")
    return _active_mapper


def model_to_screen(
    x: float,
    y: float,
    mapper: CoordinateMapper | None = None,
) -> tuple[int, int]:
    """Convert model coordinates to OS screen coordinates using ``mapper`` or active mapper."""
    active = mapper if mapper is not None else get_active_mapper()
    return active.model_to_screen(x, y)


def screen_to_model(
    x: float,
    y: float,
    mapper: CoordinateMapper | None = None,
) -> tuple[float, float]:
    """Convert OS screen coordinates to model coordinates using ``mapper`` or active mapper."""
    active = mapper if mapper is not None else get_active_mapper()
    return active.screen_to_model(x, y)
