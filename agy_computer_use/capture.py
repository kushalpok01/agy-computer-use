"""DPI-aware screen capture, Z-order window occlusion masking, and high-res zoom."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from io import BytesIO
import sys
import threading
import time
from typing import Any, Sequence

import mss
from PIL import Image
import psutil

from agy_computer_use.coords import CoordinateMapper, CoordinateMode, DisplayGeometry

if sys.platform == "win32":
    import win32gui
    import win32process
else:  # pragma: no cover - non-Windows fallback
    win32gui = None  # type: ignore[assignment]
    win32process = None  # type: ignore[assignment]

_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
_PROCESS_PER_MONITOR_DPI_AWARE = 2
_ERROR_ACCESS_DENIED = 5
_E_ACCESSDENIED = -2147024891
_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_DWMWA_CLOAKED = 14
_MDT_EFFECTIVE_DPI = 0
_MONITOR_DEFAULTTONEAREST = 2
_WINDOWS_DEFAULT_DPI = 96.0
_UOI_NAME = 2

_dpi_awareness_enabled: bool = False


def get_current_desktop_name() -> str | None:
    """Return the current thread's Windows desktop name (e.g. 'Default'), or None."""
    if sys.platform != "win32":
        return None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)

        get_tid = kernel32.GetCurrentThreadId
        get_tid.argtypes = []
        get_tid.restype = wintypes.DWORD

        get_desk = user32.GetThreadDesktop
        get_desk.argtypes = [wintypes.DWORD]
        get_desk.restype = wintypes.HANDLE

        hdesk = get_desk(get_tid())
        if not hdesk:
            return None

        buf = ctypes.create_unicode_buffer(256)
        needed = wintypes.DWORD(0)
        get_info = user32.GetUserObjectInformationW
        get_info.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        get_info.restype = wintypes.BOOL
        if not get_info(
            hdesk,
            _UOI_NAME,
            buf,
            ctypes.sizeof(buf),
            ctypes.byref(needed),
        ):
            return None
        return buf.value or None
    except (AttributeError, OSError):
        return None


def enable_dpi_awareness() -> bool:
    """Enable per-monitor v2 DPI awareness on Windows (idempotent)."""
    global _dpi_awareness_enabled
    if sys.platform != "win32":
        return False
    if _dpi_awareness_enabled:
        return True

    user32 = ctypes.WinDLL("user32", use_last_error=True)

    try:
        set_ctx = user32.SetProcessDpiAwarenessContext
        set_ctx.argtypes = [ctypes.c_void_p]
        set_ctx.restype = wintypes.BOOL
        if set_ctx(ctypes.c_void_p(_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)):
            _dpi_awareness_enabled = True
            return True
        if ctypes.get_last_error() == _ERROR_ACCESS_DENIED:
            _dpi_awareness_enabled = True
            return True
    except (AttributeError, OSError):
        pass

    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        set_awareness = shcore.SetProcessDpiAwareness
        set_awareness.argtypes = [ctypes.c_int]
        set_awareness.restype = ctypes.c_long
        hr = set_awareness(_PROCESS_PER_MONITOR_DPI_AWARE)
        if hr in (0, _E_ACCESSDENIED):
            _dpi_awareness_enabled = True
            return True
    except (AttributeError, OSError):
        pass

    try:
        set_aware = user32.SetProcessDPIAware
        set_aware.argtypes = []
        set_aware.restype = wintypes.BOOL
        if set_aware():
            _dpi_awareness_enabled = True
            return True
        is_aware = user32.IsProcessDPIAware
        is_aware.argtypes = []
        is_aware.restype = wintypes.BOOL
        if is_aware():
            _dpi_awareness_enabled = True
            return True
    except (AttributeError, OSError):
        pass

    return False


def _detect_display_dpi_scale(
    origin_x: int = 0,
    origin_y: int = 0,
    monitor_index: int = 0,
) -> float:
    """Detect OS display DPI scale factor on Windows, falling back to 1.0."""
    if sys.platform != "win32":
        return 1.0

    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        point = wintypes.POINT(0, 0) if monitor_index == 0 else wintypes.POINT(origin_x, origin_y)
        monitor_from_point = user32.MonitorFromPoint
        monitor_from_point.argtypes = [wintypes.POINT, wintypes.DWORD]
        monitor_from_point.restype = wintypes.HMONITOR
        hmonitor = monitor_from_point(point, _MONITOR_DEFAULTTONEAREST)
        if hmonitor:
            dpi_x = wintypes.UINT(0)
            dpi_y = wintypes.UINT(0)
            get_dpi_for_monitor = shcore.GetDpiForMonitor
            get_dpi_for_monitor.argtypes = [
                wintypes.HMONITOR,
                ctypes.c_int,
                ctypes.POINTER(wintypes.UINT),
                ctypes.POINTER(wintypes.UINT),
            ]
            get_dpi_for_monitor.restype = ctypes.c_long
            if get_dpi_for_monitor(
                hmonitor,
                _MDT_EFFECTIVE_DPI,
                ctypes.byref(dpi_x),
                ctypes.byref(dpi_y),
            ) == 0 and dpi_x.value > 0:
                return float(dpi_x.value) / _WINDOWS_DEFAULT_DPI
    except (AttributeError, OSError):
        pass

    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        get_dpi_for_system = user32.GetDpiForSystem
        get_dpi_for_system.argtypes = []
        get_dpi_for_system.restype = wintypes.UINT
        dpi = get_dpi_for_system()
        if dpi > 0:
            return float(dpi) / _WINDOWS_DEFAULT_DPI
    except (AttributeError, OSError):
        pass

    return 1.0


_PID_CACHE_TTL_SECONDS = 5.0
_PID_CACHE_MAX_ENTRIES = 512
_PID_CACHE_LOCK = threading.Lock()
_PID_NAME_CACHE: dict[int, tuple[float, str]] = {}


def _resolve_process_name(pid: int) -> str:
    """Resolve PID -> process executable name with a short thread-safe TTL cache."""
    if pid <= 0:
        return ""
    now = time.monotonic()
    with _PID_CACHE_LOCK:
        cached = _PID_NAME_CACHE.get(pid)
        if cached is not None and (now - cached[0]) < _PID_CACHE_TTL_SECONDS:
            return cached[1]
    try:
        name = psutil.Process(pid).name() or ""
    except Exception:
        name = ""
    with _PID_CACHE_LOCK:
        if len(_PID_NAME_CACHE) >= _PID_CACHE_MAX_ENTRIES:
            _PID_NAME_CACHE.clear()
        _PID_NAME_CACHE[pid] = (now, name)
    return name


@dataclass
class WindowRect:
    """Top-level visible window geometry and process identity in screen coordinates."""

    hwnd: int
    pid: int
    process_name: str
    title: str
    left: int
    top: int
    right: int
    bottom: int
    z_order: int


def list_visible_windows() -> list[WindowRect]:
    """Enumerate visible, unminimized, uncloaked top-level windows in Z-order."""
    if sys.platform != "win32" or win32gui is None or win32process is None:
        return []

    try:
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        dwm_get_attr = dwmapi.DwmGetWindowAttribute
        dwm_get_attr.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        dwm_get_attr.restype = ctypes.c_long
    except (AttributeError, OSError):
        dwm_get_attr = None

    windows: list[WindowRect] = []

    def _callback(hwnd: int, _lparam: Any) -> bool:
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            if win32gui.IsIconic(hwnd):
                return True

            if dwm_get_attr is not None:
                cloaked = wintypes.DWORD(0)
                hr_cloaked = dwm_get_attr(
                    hwnd,
                    _DWMWA_CLOAKED,
                    ctypes.byref(cloaked),
                    ctypes.sizeof(cloaked),
                )
                if hr_cloaked == 0 and cloaked.value != 0:
                    return True

            rect_got = False
            left = top = right = bottom = 0
            if dwm_get_attr is not None:
                dwm_rect = wintypes.RECT()
                hr_rect = dwm_get_attr(
                    hwnd,
                    _DWMWA_EXTENDED_FRAME_BOUNDS,
                    ctypes.byref(dwm_rect),
                    ctypes.sizeof(dwm_rect),
                )
                if hr_rect == 0:
                    left, top, right, bottom = (
                        int(dwm_rect.left),
                        int(dwm_rect.top),
                        int(dwm_rect.right),
                        int(dwm_rect.bottom),
                    )
                    rect_got = True

            if not rect_got:
                left, top, right, bottom = win32gui.GetWindowRect(hwnd)

            if right <= left or bottom <= top:
                return True

            pid = 0
            try:
                _, raw_pid = win32process.GetWindowThreadProcessId(hwnd)
                pid = int(raw_pid)
            except Exception:
                pid = 0

            process_name = _resolve_process_name(pid)

            try:
                title = win32gui.GetWindowText(hwnd) or ""
            except Exception:
                title = ""

            windows.append(
                WindowRect(
                    hwnd=int(hwnd),
                    pid=pid,
                    process_name=process_name,
                    title=title,
                    left=int(left),
                    top=int(top),
                    right=int(right),
                    bottom=int(bottom),
                    z_order=len(windows),
                )
            )
        except Exception:
            return True
        return True

    try:
        ctypes.WinDLL("kernel32", use_last_error=False).SetLastError(0)
        win32gui.EnumWindows(_callback, None)
    except win32gui.error as exc:
        # On an empty desktop (0 top-level windows), EnumWindows returns FALSE
        # with GetLastError() == 0, which pywin32 raises as winerror 0.
        if getattr(exc, "winerror", None) != 0 or windows:
            raise
    return windows


def subtract_rect(
    base: tuple[int, int, int, int],
    occluder: tuple[int, int, int, int],
) -> list[tuple[int, int, int, int]]:
    """Subtract occluder from base, returning up to 4 non-overlapping strips."""
    bl, bt, br, bb = base
    ol, ot, or_, ob = occluder
    if bl >= br or bt >= bb:
        return []

    il = max(bl, ol)
    it = max(bt, ot)
    ir = min(br, or_)
    ib = min(bb, ob)

    if il >= ir or it >= ib:
        return [(bl, bt, br, bb)]

    strips: list[tuple[int, int, int, int]] = []
    if bt < it:
        strips.append((bl, bt, br, it))
    if ib < bb:
        strips.append((bl, ib, br, bb))
    if bl < il:
        strips.append((bl, it, il, ib))
    if ir < br:
        strips.append((ir, it, br, ib))
    return strips


def compute_excluded_capture_rects(
    windows: list[WindowRect],
    excluded_hwnds: set[int],
    mapper: CoordinateMapper,
) -> list[tuple[int, int, int, int]]:
    """Compute visible capture-space strips for excluded windows respecting Z-order."""
    if not windows or not excluded_hwnds:
        return []

    higher_occluders: list[tuple[int, int, int, int]] = []
    excluded_rects: list[tuple[int, int, int, int]] = []

    for win in sorted(windows, key=lambda w: w.z_order):
        crect = mapper.screen_rect_to_capture_rect(win.left, win.top, win.right, win.bottom)
        if crect is None:
            continue
        if win.hwnd in excluded_hwnds:
            pieces = [crect]
            for occ in higher_occluders:
                next_pieces: list[tuple[int, int, int, int]] = []
                for piece in pieces:
                    next_pieces.extend(subtract_rect(piece, occ))
                pieces = next_pieces
                if not pieces:
                    break
            excluded_rects.extend(pieces)
        else:
            higher_occluders.append(crect)

    return excluded_rects


def apply_window_mask(
    image: Image.Image,
    rects: list[tuple[int, int, int, int]],
    fill: tuple[int, int, int] = (20, 20, 20),
) -> Image.Image:
    """Return a copy of image with excluded capture rects filled solidly."""
    masked = image.copy()
    width, height = masked.size
    for left, top, right, bottom in rects:
        cl = max(0, left)
        ct = max(0, top)
        cr = min(width, right)
        cb = min(height, bottom)
        if cr > cl and cb > ct:
            masked.paste(fill, (cl, ct, cr, cb))
    return masked


@dataclass
class CaptureResult:
    """Encoded screenshot bytes paired with coordinate mapper and metadata."""

    image_bytes: bytes
    mime_type: str
    metadata: dict[str, Any]
    mapper: CoordinateMapper
    excluded_window_count: int = 0


class ScreenCapture:
    """Cross-monitor, DPI-aware screen capture with window isolation and zoom."""

    def __init__(
        self,
        coordinate_mode: CoordinateMode = "normalized_1000",
        max_long_edge: int = 1280,
        image_format: str = "PNG",
        jpeg_quality: int = 85,
        monitor_index: int = 0,
        always_exclude_processes: Sequence[str] = (),
    ) -> None:
        fmt = image_format.upper()
        if fmt == "JPG":
            fmt = "JPEG"
        if fmt not in ("PNG", "JPEG"):
            raise ValueError(f"Unsupported image_format: {image_format!r}")
        if not 1 <= jpeg_quality <= 100:
            raise ValueError(f"jpeg_quality must be in 1..100, got {jpeg_quality}")
        if monitor_index < 0:
            raise ValueError(f"monitor_index must be >= 0, got {monitor_index}")

        self.coordinate_mode: CoordinateMode = coordinate_mode
        self.max_long_edge = max_long_edge
        self.image_format = fmt
        self.jpeg_quality = jpeg_quality
        self.monitor_index = monitor_index
        self.always_exclude_processes: tuple[str, ...] = tuple(always_exclude_processes)
        self.dpi_aware = enable_dpi_awareness()
        self._tls = threading.local()

    def _get_thread_sct(self) -> Any:
        sct = getattr(self._tls, "sct", None)
        if sct is None:
            mss_cls = getattr(mss, "MSS", mss.mss)
            sct = mss_cls()
            self._tls.sct = sct
        return sct

    def _reset_thread_sct(self) -> None:
        sct = getattr(self._tls, "sct", None)
        self._tls.sct = None
        if sct is not None:
            close_fn = getattr(sct, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass

    def get_geometry(
        self,
        monitor_index: int | None = None,
        sct: Any = None,
    ) -> DisplayGeometry:
        """Read monitor bounds from mss and OS DPI scale into DisplayGeometry."""
        idx = self.monitor_index if monitor_index is None else monitor_index
        if sct is None:
            own_sct = self._get_thread_sct()
            try:
                return self._geometry_from_sct(own_sct, idx)
            except Exception:
                self._reset_thread_sct()
                raise
        return self._geometry_from_sct(sct, idx)

    def _geometry_from_sct(self, sct: Any, idx: int) -> DisplayGeometry:
        monitors = sct.monitors
        if idx < 0 or idx >= len(monitors):
            raise ValueError(
                f"monitor_index {idx} out of range (0..{len(monitors) - 1})"
            )
        mon = monitors[idx]
        origin_x = int(mon["left"])
        origin_y = int(mon["top"])
        capture_width = int(mon["width"])
        capture_height = int(mon["height"])

        display_dpi_scale = _detect_display_dpi_scale(
            origin_x=origin_x,
            origin_y=origin_y,
            monitor_index=idx,
        )
        dpi_scale = 1.0 if (sys.platform == "win32" and self.dpi_aware) else 1.0

        return DisplayGeometry(
            origin_x=origin_x,
            origin_y=origin_y,
            capture_width=capture_width,
            capture_height=capture_height,
            dpi_scale=dpi_scale,
            display_dpi_scale=display_dpi_scale,
        )

    def _grab_native(
        self,
        monitor_index: int,
        sct: Any = None,
    ) -> tuple[DisplayGeometry, Image.Image]:
        if sct is None:
            own_sct = self._get_thread_sct()
            try:
                return self._grab_from_sct(own_sct, monitor_index)
            except Exception:
                self._reset_thread_sct()
                raise
        return self._grab_from_sct(sct, monitor_index)

    def _grab_from_sct(
        self,
        sct: Any,
        monitor_index: int,
    ) -> tuple[DisplayGeometry, Image.Image]:
        geometry = self.get_geometry(monitor_index=monitor_index, sct=sct)
        mon = sct.monitors[monitor_index]
        raw = sct.grab(mon)
        image = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        return geometry, image

    def _mask_excluded_windows(
        self,
        image: Image.Image,
        mapper: CoordinateMapper,
        excluded_hwnds: set[int] | None,
        excluded_processes: set[str] | None,
        include_always_excluded: bool,
        windows: list[WindowRect] | None,
    ) -> tuple[Image.Image, int]:
        target_procs: set[str] = set()
        if include_always_excluded:
            target_procs.update(
                proc.lower() for proc in self.always_exclude_processes if proc
            )
        if excluded_processes:
            target_procs.update(proc.lower() for proc in excluded_processes if proc)

        target_hwnds: set[int] = set(excluded_hwnds) if excluded_hwnds else set()
        if not target_hwnds and not target_procs:
            return image, 0

        window_list = list_visible_windows() if windows is None else windows
        if not window_list:
            return image, 0

        if target_procs:
            for win in window_list:
                if win.process_name.lower() in target_procs:
                    target_hwnds.add(win.hwnd)

        if not target_hwnds:
            return image, 0

        excluded_count = sum(
            1
            for win in window_list
            if win.hwnd in target_hwnds
            and mapper.screen_rect_to_capture_rect(
                win.left, win.top, win.right, win.bottom
            )
            is not None
        )
        rects = compute_excluded_capture_rects(window_list, target_hwnds, mapper)
        if not rects:
            return image, excluded_count
        return apply_window_mask(image, rects), excluded_count

    def _encode_image(self, image: Image.Image) -> tuple[bytes, str]:
        buf = BytesIO()
        if self.image_format == "JPEG":
            image.save(buf, format="JPEG", quality=self.jpeg_quality)
            return buf.getvalue(), "image/jpeg"
        image.save(buf, format="PNG", compress_level=1)
        return buf.getvalue(), "image/png"

    def capture(
        self,
        monitor_index: int | None = None,
        excluded_hwnds: set[int] | None = None,
        excluded_processes: set[str] | None = None,
        include_always_excluded: bool = True,
        windows: list[WindowRect] | None = None,
        sct: Any = None,
    ) -> CaptureResult:
        """Capture screen, mask excluded windows, downscale via mapper, and encode."""
        idx = self.monitor_index if monitor_index is None else monitor_index
        geometry, native_image = self._grab_native(idx, sct=sct)
        mapper = CoordinateMapper(
            geometry,
            mode=self.coordinate_mode,
            max_long_edge=self.max_long_edge,
        )

        masked_image, excluded_count = self._mask_excluded_windows(
            native_image,
            mapper,
            excluded_hwnds=excluded_hwnds,
            excluded_processes=excluded_processes,
            include_always_excluded=include_always_excluded,
            windows=windows,
        )

        target_size = (mapper.model_width, mapper.model_height)
        if masked_image.size != target_size:
            model_image = masked_image.resize(target_size, Image.Resampling.BILINEAR)
        else:
            model_image = masked_image

        image_bytes, mime_type = self._encode_image(model_image)
        meta = mapper.metadata()
        meta["image_format"] = self.image_format
        meta["excluded_window_count"] = excluded_count

        return CaptureResult(
            image_bytes=image_bytes,
            mime_type=mime_type,
            metadata=meta,
            mapper=mapper,
            excluded_window_count=excluded_count,
        )

    def zoom(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        monitor_index: int | None = None,
        excluded_hwnds: set[int] | None = None,
        excluded_processes: set[str] | None = None,
        include_always_excluded: bool = True,
        windows: list[WindowRect] | None = None,
        sct: Any = None,
    ) -> CaptureResult:
        """Capture native screen, crop high-res box via mapper, and encode zoomed view."""
        idx = self.monitor_index if monitor_index is None else monitor_index
        geometry, native_image = self._grab_native(idx, sct=sct)
        mapper = CoordinateMapper(
            geometry,
            mode=self.coordinate_mode,
            max_long_edge=self.max_long_edge,
        )

        masked_image, excluded_count = self._mask_excluded_windows(
            native_image,
            mapper,
            excluded_hwnds=excluded_hwnds,
            excluded_processes=excluded_processes,
            include_always_excluded=include_always_excluded,
            windows=windows,
        )

        crop_box = mapper.model_box_to_capture_box(x1, y1, x2, y2)
        cropped = masked_image.crop(crop_box)
        target_size = mapper.zoom_dimensions(cropped.width, cropped.height)
        if (cropped.width, cropped.height) != target_size:
            zoomed = cropped.resize(target_size, Image.Resampling.LANCZOS)
        else:
            zoomed = cropped

        image_bytes, mime_type = self._encode_image(zoomed)
        meta = mapper.zoom_metadata(
            crop_box=crop_box,
            zoomed_width=zoomed.width,
            zoomed_height=zoomed.height,
            crop_box_model=[x1, y1, x2, y2],
        )
        meta["image_format"] = self.image_format
        meta["excluded_window_count"] = excluded_count

        return CaptureResult(
            image_bytes=image_bytes,
            mime_type=mime_type,
            metadata=meta,
            mapper=mapper,
            excluded_window_count=excluded_count,
        )
