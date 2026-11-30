"""Safe, abort-aware, rate-limited input driver with dry-run default and Win32 SendInput."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
import ctypes
from ctypes import wintypes
import logging
import sys
import threading
import time
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field

from agy_computer_use import coords
from agy_computer_use.config import AppConfig
from agy_computer_use.coords import CoordinateMapper
from agy_computer_use.killswitch import AbortState

logger = logging.getLogger(__name__)

# Win32 SendInput constants
_INPUT_MOUSE = 0
_INPUT_KEYBOARD = 1

_MOUSEEVENTF_MOVE = 0x0001
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_MIDDLEDOWN = 0x0020
_MOUSEEVENTF_MIDDLEUP = 0x0040
_MOUSEEVENTF_WHEEL = 0x0800
_MOUSEEVENTF_HWHEEL = 0x1000
_MOUSEEVENTF_ABSOLUTE = 0x8000
_MOUSEEVENTF_VIRTUALDESK = 0x4000

_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004

_WHEEL_DELTA = 120

# Win32 GetSystemMetrics indices for virtual desktop bounds
_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79

# Win32 UIPI / Token inspection constants
_GA_ROOT = 2
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_QUERY = 0x0008
_TOKEN_ELEVATION = 20
_TOKEN_INTEGRITY_LEVEL = 25
_ERROR_ACCESS_DENIED = 5
_SECURITY_MANDATORY_HIGH_RID = 0x3000

_VK_BACK = 0x08
_VK_TAB = 0x09
_VK_RETURN = 0x0D
_VK_SHIFT = 0x10
_VK_CONTROL = 0x11
_VK_MENU = 0x12
_VK_ESCAPE = 0x1B
_VK_SPACE = 0x20
_VK_PRIOR = 0x21
_VK_NEXT = 0x22
_VK_END = 0x23
_VK_HOME = 0x24
_VK_LEFT = 0x25
_VK_UP = 0x26
_VK_RIGHT = 0x27
_VK_DOWN = 0x28
_VK_INSERT = 0x2D
_VK_DELETE = 0x2E
_VK_LWIN = 0x5B

_MODIFIER_KEYS: dict[str, tuple[str, int]] = {
    "ctrl": ("ctrl", _VK_CONTROL),
    "control": ("ctrl", _VK_CONTROL),
    "shift": ("shift", _VK_SHIFT),
    "alt": ("alt", _VK_MENU),
    "option": ("alt", _VK_MENU),
    "win": ("win", _VK_LWIN),
    "cmd": ("win", _VK_LWIN),
    "super": ("win", _VK_LWIN),
    "meta": ("win", _VK_LWIN),
}

_NAMED_KEYS: dict[str, tuple[str, int]] = {
    "enter": ("enter", _VK_RETURN),
    "return": ("enter", _VK_RETURN),
    "tab": ("tab", _VK_TAB),
    "esc": ("esc", _VK_ESCAPE),
    "escape": ("esc", _VK_ESCAPE),
    "space": ("space", _VK_SPACE),
    "backspace": ("backspace", _VK_BACK),
    "delete": ("delete", _VK_DELETE),
    "del": ("delete", _VK_DELETE),
    "insert": ("insert", _VK_INSERT),
    "home": ("home", _VK_HOME),
    "end": ("end", _VK_END),
    "pageup": ("pageup", _VK_PRIOR),
    "pgup": ("pageup", _VK_PRIOR),
    "pagedown": ("pagedown", _VK_NEXT),
    "pgdn": ("pagedown", _VK_NEXT),
    "up": ("up", _VK_UP),
    "down": ("down", _VK_DOWN),
    "left": ("left", _VK_LEFT),
    "right": ("right", _VK_RIGHT),
    "-": ("-", 0xBD),
    "=": ("=", 0xBB),
    "[": ("[", 0xDB),
    "]": ("]", 0xDD),
    "\\": ("\\", 0xDC),
    ";": (";", 0xBA),
    "'": ("'", 0xDE),
    ",": (",", 0xBC),
    ".": (".", 0xBE),
    "/": ("/", 0xBF),
    "`": ("`", 0xC0),
}

for _code in range(ord("a"), ord("z") + 1):
    _ch = chr(_code)
    _NAMED_KEYS[_ch] = (_ch, ord(_ch.upper()))

for _digit in range(0, 10):
    _dch = str(_digit)
    _NAMED_KEYS[_dch] = (_dch, 0x30 + _digit)

for _fn in range(1, 25):
    _fname = f"f{_fn}"
    _NAMED_KEYS[_fname] = (_fname, 0x6F + _fn)

_EXTENDED_VKS: frozenset[int] = frozenset(
    {
        _VK_LWIN,
        _VK_INSERT,
        _VK_DELETE,
        _VK_HOME,
        _VK_END,
        _VK_PRIOR,
        _VK_NEXT,
        _VK_LEFT,
        _VK_UP,
        _VK_RIGHT,
        _VK_DOWN,
    }
)

_MOUSE_BUTTON_FLAGS: dict[str, tuple[int, int]] = {
    "left": (_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP),
    "right": (_MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP),
    "middle": (_MOUSEEVENTF_MIDDLEDOWN, _MOUSEEVENTF_MIDDLEUP),
}

_REFUSED_ERROR_MESSAGE = (
    "Real input injection is disabled until Phase 3 approvals are active. "
    "Set both input.dry_run = false and input.allow_unapproved = true in config.toml."
)
_UIPI_ERROR_MESSAGE = (
    "Target window is elevated; this server is not. Input was not delivered."
)

_ULONG_PTR = (
    ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong
)


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("union",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUT_UNION),
    ]


class _SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("Sid", ctypes.c_void_p),
        ("Attributes", wintypes.DWORD),
    ]


class _TOKEN_MANDATORY_LABEL(ctypes.Structure):
    _fields_ = [("Label", _SID_AND_ATTRIBUTES)]


class RateLimitExceededError(RuntimeError):
    """Raised when the sliding-window input rate limit is reached."""


class ElevatedTargetError(PermissionError):
    """Raised when input targets an elevated window from a non-elevated server."""


class UnapprovedInputError(PermissionError):
    """Raised when live input injection is attempted without explicit opt-in."""


class _SendInputFailure(RuntimeError):
    """Internal error signaling SendInput failure so finally blocks can release state."""


class InputActionResult(BaseModel):
    """Structured result returned by all input driver operations."""

    status: Literal[
        "ok",
        "dry_run",
        "aborted_by_user",
        "error",
        "rate_limited",
        "refused",
    ]
    action: str
    screen_coords: tuple[int, int] | None = None
    end_screen_coords: tuple[int, int] | None = None
    model_coords: tuple[float, float] | None = None
    error: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class RateLimiter:
    """Thread-safe sliding 60-second action rate limiter."""

    WINDOW_SECONDS: float = 60.0

    def __init__(
        self,
        max_actions_per_minute: int = 30,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_actions_per_minute <= 0:
            raise ValueError("max_actions_per_minute must be positive")
        self._max_actions_per_minute = max_actions_per_minute
        self._clock = clock
        self._lock = threading.Lock()
        self._timestamps: deque[float] = deque()

    @property
    def max_actions_per_minute(self) -> int:
        """Maximum permitted actions within any 60-second window."""
        return self._max_actions_per_minute

    def check_and_record(self) -> None:
        """Record an action timestamp or raise RateLimitExceededError if limit reached."""
        with self._lock:
            now = self._clock()
            cutoff = now - self.WINDOW_SECONDS
            while self._timestamps and self._timestamps[0] <= cutoff:
                self._timestamps.popleft()

            if len(self._timestamps) >= self._max_actions_per_minute:
                raise RateLimitExceededError(
                    f"Rate limit exceeded: maximum {self._max_actions_per_minute} "
                    f"actions per {int(self.WINDOW_SECONDS)}s"
                )
            self._timestamps.append(now)


def parse_key_combo(
    combo: str,
) -> tuple[list[tuple[str, int]], tuple[str, int] | None]:
    """Parse a key combo string into modifier (name, vk) pairs and optional main key."""
    if not isinstance(combo, str) or not combo.strip():
        raise ValueError("Key combo must be a non-empty string")

    raw_parts = combo.split("+")
    if any(not part.strip() for part in raw_parts):
        raise ValueError(f"Invalid key combo syntax: {combo!r}")

    modifiers: list[tuple[str, int]] = []
    seen_modifier_vks: set[int] = set()
    main_key: tuple[str, int] | None = None

    for raw_part in raw_parts:
        token = raw_part.strip().lower()
        if token in _MODIFIER_KEYS:
            mod_pair = _MODIFIER_KEYS[token]
            if mod_pair[1] not in seen_modifier_vks:
                seen_modifier_vks.add(mod_pair[1])
                modifiers.append(mod_pair)
        elif token in _NAMED_KEYS:
            if main_key is not None:
                raise ValueError(
                    f"Key combo {combo!r} contains multiple non-modifier keys"
                )
            main_key = _NAMED_KEYS[token]
        else:
            raise ValueError(f"Unknown key token {token!r} in combo {combo!r}")

    return modifiers, main_key


class InputDriver(ABC):
    """Abstract base class for platform OS input drivers."""

    @abstractmethod
    def move(
        self,
        x: float,
        y: float,
        mapper: CoordinateMapper | None = None,
        approval_granted: bool = False,
    ) -> InputActionResult:
        """Move the pointer to model coordinates (x, y)."""

    @abstractmethod
    def click(
        self,
        x: float,
        y: float,
        mapper: CoordinateMapper | None = None,
        button: str = "left",
        approval_granted: bool = False,
    ) -> InputActionResult:
        """Click a mouse button at model coordinates (x, y)."""

    @abstractmethod
    def double_click(
        self,
        x: float,
        y: float,
        mapper: CoordinateMapper | None = None,
        approval_granted: bool = False,
    ) -> InputActionResult:
        """Double-click the left mouse button at model coordinates (x, y)."""

    @abstractmethod
    def right_click(
        self,
        x: float,
        y: float,
        mapper: CoordinateMapper | None = None,
        approval_granted: bool = False,
    ) -> InputActionResult:
        """Right-click at model coordinates (x, y)."""

    @abstractmethod
    def drag(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        mapper: CoordinateMapper | None = None,
        button: str = "left",
        duration: float | None = None,
        steps: int | None = None,
        approval_granted: bool = False,
    ) -> InputActionResult:
        """Drag from (x1, y1) to (x2, y2) while holding button."""

    @abstractmethod
    def scroll(
        self,
        x: float,
        y: float,
        dx: int,
        dy: int,
        mapper: CoordinateMapper | None = None,
        approval_granted: bool = False,
    ) -> InputActionResult:
        """Scroll horizontally (dx) and vertically (dy) at model coordinates (x, y)."""

    @abstractmethod
    def type_text(
        self,
        text: str,
        approval_granted: bool = False,
    ) -> InputActionResult:
        """Type Unicode text using keyboard events."""

    @abstractmethod
    def key_combo(
        self,
        combo: str,
        approval_granted: bool = False,
    ) -> InputActionResult:
        """Press and release a keyboard shortcut or key combo."""

    @abstractmethod
    def cursor_position(
        self,
        mapper: CoordinateMapper | None = None,
    ) -> InputActionResult:
        """Read the current pointer position in screen and model coordinates."""


def _win32_virtual_screen() -> tuple[int, int, int, int]:
    if sys.platform != "win32":
        return (0, 0, 1920, 1080)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    vx = int(user32.GetSystemMetrics(_SM_XVIRTUALSCREEN))
    vy = int(user32.GetSystemMetrics(_SM_YVIRTUALSCREEN))
    vw = int(user32.GetSystemMetrics(_SM_CXVIRTUALSCREEN))
    vh = int(user32.GetSystemMetrics(_SM_CYVIRTUALSCREEN))
    return (vx, vy, max(1, vw), max(1, vh))


def _win32_get_cursor_pos() -> tuple[int, int]:
    if sys.platform != "win32":
        return (0, 0)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    pt = wintypes.POINT()
    if not user32.GetCursorPos(ctypes.byref(pt)):
        err = ctypes.get_last_error()
        raise OSError(f"GetCursorPos failed (last_error={err})")
    return (int(pt.x), int(pt.y))


def _win32_send_input(events: list[dict[str, Any]]) -> int:
    if not events:
        return 0
    if sys.platform != "win32":
        raise RuntimeError("Win32 SendInput is only supported on Windows")

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    map_vk = user32.MapVirtualKeyW
    map_vk.argtypes = [wintypes.UINT, wintypes.UINT]
    map_vk.restype = wintypes.UINT

    structs: list[_INPUT] = []
    for ev in events:
        if ev["type"] == "mouse":
            mouse_data = int(ev.get("mouseData", 0)) & 0xFFFFFFFF
            structs.append(
                _INPUT(
                    type=_INPUT_MOUSE,
                    mi=_MOUSEINPUT(
                        dx=int(ev.get("dx", 0)),
                        dy=int(ev.get("dy", 0)),
                        mouseData=mouse_data,
                        dwFlags=int(ev.get("dwFlags", 0)),
                        time=0,
                        dwExtraInfo=0,
                    ),
                )
            )
        elif ev["type"] == "keyboard":
            w_vk = int(ev.get("wVk", 0))
            w_scan = int(ev.get("wScan", 0))
            dw_flags = int(ev.get("dwFlags", 0))
            if w_vk != 0 and w_scan == 0 and not (dw_flags & _KEYEVENTF_UNICODE):
                w_scan = int(map_vk(w_vk, 0))
            structs.append(
                _INPUT(
                    type=_INPUT_KEYBOARD,
                    ki=_KEYBDINPUT(
                        wVk=w_vk,
                        wScan=w_scan,
                        dwFlags=dw_flags,
                        time=0,
                        dwExtraInfo=0,
                    ),
                )
            )
        else:
            raise ValueError(f"Unsupported event type: {ev['type']!r}")

    input_array = (_INPUT * len(structs))(*structs)
    send_input = user32.SendInput
    send_input.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
    send_input.restype = wintypes.UINT
    return int(send_input(len(structs), input_array, ctypes.sizeof(_INPUT)))


def _query_token_elevation_and_integrity(
    advapi32: Any,
    token_handle: wintypes.HANDLE,
) -> tuple[bool, int]:
    elevation = wintypes.DWORD(0)
    ret_len = wintypes.DWORD(0)
    ok_elev = advapi32.GetTokenInformation(
        token_handle,
        _TOKEN_ELEVATION,
        ctypes.byref(elevation),
        ctypes.sizeof(elevation),
        ctypes.byref(ret_len),
    )
    is_elevated = bool(ok_elev and elevation.value != 0)

    integrity_rid = 0
    needed = wintypes.DWORD(0)
    advapi32.GetTokenInformation(
        token_handle,
        _TOKEN_INTEGRITY_LEVEL,
        None,
        0,
        ctypes.byref(needed),
    )
    if needed.value > 0:
        buf = ctypes.create_string_buffer(needed.value)
        if advapi32.GetTokenInformation(
            token_handle,
            _TOKEN_INTEGRITY_LEVEL,
            buf,
            needed.value,
            ctypes.byref(needed),
        ):
            label = ctypes.cast(buf, ctypes.POINTER(_TOKEN_MANDATORY_LABEL)).contents
            sid_ptr = ctypes.c_void_p(label.Label.Sid)
            if sid_ptr.value:
                count_ptr = advapi32.GetSidSubAuthorityCount(sid_ptr)
                if count_ptr:
                    count = int(ctypes.cast(count_ptr, ctypes.POINTER(ctypes.c_ubyte)).contents.value)
                    if count > 0:
                        rid_ptr = advapi32.GetSidSubAuthority(sid_ptr, count - 1)
                        if rid_ptr:
                            integrity_rid = int(
                                ctypes.cast(rid_ptr, ctypes.POINTER(wintypes.DWORD)).contents.value
                            )

    return is_elevated, integrity_rid


def _win32_is_target_elevated(sx: int | None, sy: int | None) -> bool:
    if sys.platform != "win32":
        return False

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
    advapi32.GetSidSubAuthorityCount.restype = ctypes.c_void_p
    advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    advapi32.GetSidSubAuthority.restype = ctypes.c_void_p

    self_elevated = False
    self_il = 0
    self_token = wintypes.HANDLE()
    if advapi32.OpenProcessToken(
        kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(self_token)
    ):
        try:
            self_elevated, self_il = _query_token_elevation_and_integrity(
                advapi32, self_token
            )
        finally:
            kernel32.CloseHandle(self_token)

    hwnd = None
    if sx is not None and sy is not None:
        hwnd = user32.WindowFromPoint(wintypes.POINT(int(sx), int(sy)))
        if hwnd:
            root = user32.GetAncestor(hwnd, _GA_ROOT)
            if root:
                hwnd = root
    if not hwnd:
        hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return False

    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return False

    proc_handle = kernel32.OpenProcess(
        _PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value
    )
    if not proc_handle:
        err = ctypes.get_last_error()
        return err == _ERROR_ACCESS_DENIED and not self_elevated

    try:
        target_token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(
            proc_handle, _TOKEN_QUERY, ctypes.byref(target_token)
        ):
            err = ctypes.get_last_error()
            return err == _ERROR_ACCESS_DENIED and not self_elevated
        try:
            target_elevated, target_il = _query_token_elevation_and_integrity(
                advapi32, target_token
            )
        finally:
            kernel32.CloseHandle(target_token)
    finally:
        kernel32.CloseHandle(proc_handle)

    if target_elevated and not self_elevated:
        return True
    if target_il > max(self_il, _SECURITY_MANDATORY_HIGH_RID - 1) and target_il > self_il:
        return True
    return False


class WindowsInputDriver(InputDriver):
    """Windows input driver backed by Win32 SendInput with strict safety gates."""

    def __init__(
        self,
        abort_state: AbortState,
        *,
        dry_run: bool = True,
        allow_unapproved: bool = False,
        max_actions_per_minute: int = 30,
        drag_duration: float = 0.25,
        drag_steps: int = 20,
        type_chunk_size: int = 8,
        type_chunk_delay: float = 0.015,
        clock: Callable[[], float] = time.monotonic,
        send_input_fn: Callable[[list[dict[str, Any]]], int] | None = None,
        uipi_check_fn: Callable[[int, int], bool] | None = None,
        get_cursor_pos_fn: Callable[[], tuple[int, int]] | None = None,
        virtual_screen_fn: Callable[[], tuple[int, int, int, int]] | None = None,
        action_logger: logging.Logger | None = None,
    ) -> None:
        if drag_duration < 0.0:
            raise ValueError("drag_duration must be non-negative")
        if drag_steps < 1:
            raise ValueError("drag_steps must be at least 1")
        if type_chunk_size < 1:
            raise ValueError("type_chunk_size must be at least 1")
        if type_chunk_delay < 0.0:
            raise ValueError("type_chunk_delay must be non-negative")

        self._abort_state = abort_state
        self._dry_run = bool(dry_run)
        self._allow_unapproved = bool(allow_unapproved)
        self._rate_limiter = RateLimiter(
            max_actions_per_minute=max_actions_per_minute,
            clock=clock,
        )
        self._drag_duration = float(drag_duration)
        self._drag_steps = int(drag_steps)
        self._type_chunk_size = int(type_chunk_size)
        self._type_chunk_delay = float(type_chunk_delay)
        self._send_input_fn = send_input_fn
        self._uipi_check_fn = uipi_check_fn
        self._get_cursor_pos_fn = get_cursor_pos_fn
        self._virtual_screen_fn = virtual_screen_fn
        self._logger = action_logger or logger

        self.action_log: list[str] = []
        self._last_dry_run_pos: tuple[int, int] | None = None

        self._held_lock = threading.Lock()
        self._held_buttons: set[str] = set()
        self._held_modifiers: list[tuple[str, int]] = []

        self._abort_state.register_release_callback(self._release_held_inputs)

        if not self._dry_run and self._allow_unapproved:
            self._logger.warning(
                "LIVE INPUT INJECTION ACTIVE (dry_run=False, allow_unapproved=True): "
                "real OS input events will be dispatched without interactive approvals."
            )

    @property
    def rate_limiter(self) -> RateLimiter:
        """Sliding-window rate limiter protecting acting operations."""
        return self._rate_limiter

    def _aborted_result(self, action: str) -> InputActionResult:
        return InputActionResult(
            status="aborted_by_user",
            action=action,
            details=self._abort_state.aborted_result(),
        )

    def _check_rate_limit(self, action: str) -> InputActionResult | None:
        try:
            self._rate_limiter.check_and_record()
            return None
        except RateLimitExceededError as exc:
            return InputActionResult(
                status="rate_limited",
                action=action,
                error=str(exc),
            )

    def _record_dry_run(self, line: str) -> None:
        self.action_log.append(line)
        self._logger.info(line)

    def _is_target_elevated(self, sx: int | None, sy: int | None) -> bool:
        if self._uipi_check_fn is not None:
            px = 0 if sx is None else int(sx)
            py = 0 if sy is None else int(sy)
            return bool(self._uipi_check_fn(px, py))
        return _win32_is_target_elevated(sx, sy)

    def _get_virtual_screen(self) -> tuple[int, int, int, int]:
        if self._virtual_screen_fn is not None:
            vx, vy, vw, vh = self._virtual_screen_fn()
            return int(vx), int(vy), max(1, int(vw)), max(1, int(vh))
        return _win32_virtual_screen()

    def _encode_virtual_coords(self, sx: int, sy: int) -> tuple[int, int]:
        vx, vy, vw, vh = self._get_virtual_screen()
        clamped_x = min(max(int(sx), vx), vx + vw - 1)
        clamped_y = min(max(int(sy), vy), vy + vh - 1)

        if vw <= 1:
            dx = 0
        else:
            dx = round((clamped_x - vx) * 65535 / (vw - 1))
        if vh <= 1:
            dy = 0
        else:
            dy = round((clamped_y - vy) * 65535 / (vh - 1))

        return min(max(dx, 0), 65535), min(max(dy, 0), 65535)

    def _mouse_move_event(self, sx: int, sy: int) -> dict[str, Any]:
        dx, dy = self._encode_virtual_coords(sx, sy)
        return {
            "type": "mouse",
            "dx": dx,
            "dy": dy,
            "mouseData": 0,
            "dwFlags": _MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK,
        }

    def _mouse_button_event(self, button: str, *, down: bool) -> dict[str, Any]:
        btn = button.lower()
        if btn not in _MOUSE_BUTTON_FLAGS:
            raise ValueError(f"Unsupported mouse button: {button!r}")
        down_flag, up_flag = _MOUSE_BUTTON_FLAGS[btn]
        return {
            "type": "mouse",
            "dx": 0,
            "dy": 0,
            "mouseData": 0,
            "dwFlags": down_flag if down else up_flag,
        }

    def _key_vk_event(self, vk: int, *, down: bool) -> dict[str, Any]:
        flags = 0
        if vk in _EXTENDED_VKS:
            flags |= _KEYEVENTF_EXTENDEDKEY
        if not down:
            flags |= _KEYEVENTF_KEYUP
        return {
            "type": "keyboard",
            "wVk": int(vk),
            "wScan": 0,
            "dwFlags": flags,
        }

    def _key_unicode_event(self, code_unit: int, *, down: bool) -> dict[str, Any]:
        flags = _KEYEVENTF_UNICODE
        if not down:
            flags |= _KEYEVENTF_KEYUP
        return {
            "type": "keyboard",
            "wVk": 0,
            "wScan": int(code_unit),
            "dwFlags": flags,
        }

    def _dispatch_events(self, events: list[dict[str, Any]]) -> int:
        if self._send_input_fn is not None:
            return int(self._send_input_fn(events))
        return _win32_send_input(events)

    def _send_events(
        self,
        events: list[dict[str, Any]],
        sx: int | None = None,
        sy: int | None = None,
    ) -> None:
        if not events:
            return
        sent = self._dispatch_events(events)
        if sent < len(events):
            last_error = ctypes.get_last_error() if self._send_input_fn is None and sys.platform == "win32" else 0
            if self._is_target_elevated(sx, sy):
                raise _SendInputFailure(_UIPI_ERROR_MESSAGE)
            raise _SendInputFailure(
                f"SendInput delivered {sent}/{len(events)} events (last_error={last_error})"
            )

    def _release_mouse_button(self, button: str) -> None:
        btn = button.lower()
        with self._held_lock:
            if btn not in self._held_buttons:
                return
            self._held_buttons.discard(btn)
        try:
            self._dispatch_events([self._mouse_button_event(btn, down=False)])
        except Exception:
            self._logger.exception("Failed releasing held mouse button %r", btn)

    def _release_modifiers_list(self, modifiers: list[tuple[str, int]]) -> None:
        to_release: list[tuple[str, int]] = []
        with self._held_lock:
            for mod in reversed(modifiers):
                if mod in self._held_modifiers:
                    self._held_modifiers.remove(mod)
                    to_release.append(mod)

        for mod_name, mod_vk in to_release:
            try:
                self._dispatch_events([self._key_vk_event(mod_vk, down=False)])
            except Exception:
                self._logger.exception(
                    "Failed releasing held modifier %s (vk=0x%X)", mod_name, mod_vk
                )

    def _release_held_inputs(self) -> None:
        with self._held_lock:
            buttons = list(self._held_buttons)
            self._held_buttons.clear()
            modifiers = list(reversed(self._held_modifiers))
            self._held_modifiers.clear()

        if self._dry_run:
            return

        for btn in buttons:
            try:
                self._dispatch_events([self._mouse_button_event(btn, down=False)])
            except Exception:
                self._logger.exception("Abort release failed for button %r", btn)

        for mod_name, mod_vk in modifiers:
            try:
                self._dispatch_events([self._key_vk_event(mod_vk, down=False)])
            except Exception:
                self._logger.exception(
                    "Abort release failed for modifier %s (vk=0x%X)", mod_name, mod_vk
                )

    def _check_live_gate(
        self,
        action: str,
        sx: int | None,
        sy: int | None,
        *,
        end_screen_coords: tuple[int, int] | None = None,
        model_coords: tuple[float, float] | None = None,
        approval_granted: bool = False,
    ) -> InputActionResult | None:
        screen_coords = (sx, sy) if sx is not None and sy is not None else None
        if not (approval_granted or self._allow_unapproved):
            return InputActionResult(
                status="refused",
                action=action,
                screen_coords=screen_coords,
                end_screen_coords=end_screen_coords,
                model_coords=model_coords,
                error=_REFUSED_ERROR_MESSAGE,
            )
        if self._is_target_elevated(sx, sy):
            return InputActionResult(
                status="error",
                action=action,
                screen_coords=screen_coords,
                end_screen_coords=end_screen_coords,
                model_coords=model_coords,
                error=_UIPI_ERROR_MESSAGE,
            )
        return None

    def move(
        self,
        x: float,
        y: float,
        mapper: CoordinateMapper | None = None,
        approval_granted: bool = False,
    ) -> InputActionResult:
        if self._abort_state.is_aborted():
            return self._aborted_result("move")
        if (rl := self._check_rate_limit("move")) is not None:
            return rl

        sx, sy = coords.model_to_screen(x, y, mapper=mapper)
        mc = (float(x), float(y))

        if self._dry_run:
            self._last_dry_run_pos = (sx, sy)
            self._record_dry_run(f"DRY_RUN move model=({x}, {y}) screen=({sx}, {sy})")
            return InputActionResult(
                status="dry_run",
                action="move",
                screen_coords=(sx, sy),
                model_coords=mc,
            )

        if (
            gate := self._check_live_gate(
                "move",
                sx,
                sy,
                model_coords=mc,
                approval_granted=approval_granted,
            )
        ) is not None:
            return gate

        try:
            self._send_events([self._mouse_move_event(sx, sy)], sx=sx, sy=sy)
        except Exception as exc:
            return InputActionResult(
                status="error",
                action="move",
                screen_coords=(sx, sy),
                model_coords=mc,
                error=str(exc),
            )

        return InputActionResult(
            status="ok",
            action="move",
            screen_coords=(sx, sy),
            model_coords=mc,
        )

    def _do_click(
        self,
        x: float,
        y: float,
        *,
        mapper: CoordinateMapper | None,
        button: str,
        action_name: str,
        approval_granted: bool = False,
    ) -> InputActionResult:
        if self._abort_state.is_aborted():
            return self._aborted_result(action_name)
        if (rl := self._check_rate_limit(action_name)) is not None:
            return rl

        btn = button.lower()
        if btn not in _MOUSE_BUTTON_FLAGS:
            raise ValueError(f"Unsupported mouse button: {button!r}")

        sx, sy = coords.model_to_screen(x, y, mapper=mapper)
        mc = (float(x), float(y))

        if self._dry_run:
            self._last_dry_run_pos = (sx, sy)
            self._record_dry_run(
                f"DRY_RUN {action_name} button={btn} model=({x}, {y}) screen=({sx}, {sy})"
            )
            return InputActionResult(
                status="dry_run",
                action=action_name,
                screen_coords=(sx, sy),
                model_coords=mc,
                details={"button": btn},
            )

        if (
            gate := self._check_live_gate(
                action_name,
                sx,
                sy,
                model_coords=mc,
                approval_granted=approval_granted,
            )
        ) is not None:
            return gate

        try:
            events = [
                self._mouse_move_event(sx, sy),
                self._mouse_button_event(btn, down=True),
                self._mouse_button_event(btn, down=False),
            ]
            self._send_events(events, sx=sx, sy=sy)
        except Exception as exc:
            return InputActionResult(
                status="error",
                action=action_name,
                screen_coords=(sx, sy),
                model_coords=mc,
                error=str(exc),
                details={"button": btn},
            )

        return InputActionResult(
            status="ok",
            action=action_name,
            screen_coords=(sx, sy),
            model_coords=mc,
            details={"button": btn},
        )

    def click(
        self,
        x: float,
        y: float,
        mapper: CoordinateMapper | None = None,
        button: str = "left",
        approval_granted: bool = False,
    ) -> InputActionResult:
        return self._do_click(
            x,
            y,
            mapper=mapper,
            button=button,
            action_name="click",
            approval_granted=approval_granted,
        )

    def right_click(
        self,
        x: float,
        y: float,
        mapper: CoordinateMapper | None = None,
        approval_granted: bool = False,
    ) -> InputActionResult:
        return self._do_click(
            x,
            y,
            mapper=mapper,
            button="right",
            action_name="right_click",
            approval_granted=approval_granted,
        )

    def double_click(
        self,
        x: float,
        y: float,
        mapper: CoordinateMapper | None = None,
        approval_granted: bool = False,
    ) -> InputActionResult:
        if self._abort_state.is_aborted():
            return self._aborted_result("double_click")
        if (rl := self._check_rate_limit("double_click")) is not None:
            return rl

        sx, sy = coords.model_to_screen(x, y, mapper=mapper)
        mc = (float(x), float(y))

        if self._dry_run:
            self._last_dry_run_pos = (sx, sy)
            self._record_dry_run(
                f"DRY_RUN double_click model=({x}, {y}) screen=({sx}, {sy})"
            )
            return InputActionResult(
                status="dry_run",
                action="double_click",
                screen_coords=(sx, sy),
                model_coords=mc,
                details={"button": "left"},
            )

        if (
            gate := self._check_live_gate(
                "double_click",
                sx,
                sy,
                model_coords=mc,
                approval_granted=approval_granted,
            )
        ) is not None:
            return gate

        try:
            first_click = [
                self._mouse_move_event(sx, sy),
                self._mouse_button_event("left", down=True),
                self._mouse_button_event("left", down=False),
            ]
            self._send_events(first_click, sx=sx, sy=sy)
            if self._abort_state.is_aborted():
                return self._aborted_result("double_click")
            second_click = [
                self._mouse_button_event("left", down=True),
                self._mouse_button_event("left", down=False),
            ]
            self._send_events(second_click, sx=sx, sy=sy)
        except Exception as exc:
            return InputActionResult(
                status="error",
                action="double_click",
                screen_coords=(sx, sy),
                model_coords=mc,
                error=str(exc),
                details={"button": "left"},
            )

        return InputActionResult(
            status="ok",
            action="double_click",
            screen_coords=(sx, sy),
            model_coords=mc,
            details={"button": "left"},
        )

    def drag(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        mapper: CoordinateMapper | None = None,
        button: str = "left",
        duration: float | None = None,
        steps: int | None = None,
        approval_granted: bool = False,
    ) -> InputActionResult:
        if self._abort_state.is_aborted():
            return self._aborted_result("drag")
        if (rl := self._check_rate_limit("drag")) is not None:
            return rl

        btn = button.lower()
        if btn not in _MOUSE_BUTTON_FLAGS:
            raise ValueError(f"Unsupported mouse button: {button!r}")

        effective_duration = (
            self._drag_duration if duration is None else max(0.0, float(duration))
        )
        effective_steps = (
            self._drag_steps if steps is None else max(1, int(steps))
        )

        sx1, sy1 = coords.model_to_screen(x1, y1, mapper=mapper)
        sx2, sy2 = coords.model_to_screen(x2, y2, mapper=mapper)
        mc = (float(x2), float(y2))

        if self._dry_run:
            self._last_dry_run_pos = (sx2, sy2)
            self._record_dry_run(
                f"DRY_RUN drag button={btn} start=({sx1}, {sy1}) end=({sx2}, {sy2}) "
                f"steps={effective_steps} duration={effective_duration}"
            )
            return InputActionResult(
                status="dry_run",
                action="drag",
                screen_coords=(sx1, sy1),
                end_screen_coords=(sx2, sy2),
                model_coords=mc,
                details={
                    "button": btn,
                    "steps": effective_steps,
                    "duration": effective_duration,
                },
            )

        if (
            gate := self._check_live_gate(
                "drag",
                sx1,
                sy1,
                end_screen_coords=(sx2, sy2),
                model_coords=mc,
                approval_granted=approval_granted,
            )
        ) is not None:
            return gate

        step_delay = effective_duration / effective_steps if effective_steps > 0 else 0.0
        aborted_mid_drag = False

        try:
            try:
                self._send_events([self._mouse_move_event(sx1, sy1)], sx=sx1, sy=sy1)
                with self._held_lock:
                    self._held_buttons.add(btn)
                self._send_events(
                    [self._mouse_button_event(btn, down=True)], sx=sx1, sy=sy1
                )

                for step_idx in range(1, effective_steps + 1):
                    if self._abort_state.is_aborted():
                        aborted_mid_drag = True
                        break
                    if step_delay > 0.0 and self._abort_state.wait(step_delay):
                        aborted_mid_drag = True
                        break
                    if self._abort_state.is_aborted():
                        aborted_mid_drag = True
                        break

                    fraction = step_idx / effective_steps
                    ix = round(sx1 + (sx2 - sx1) * fraction)
                    iy = round(sy1 + (sy2 - sy1) * fraction)
                    self._send_events([self._mouse_move_event(ix, iy)], sx=ix, sy=iy)
            finally:
                self._release_mouse_button(btn)
        except Exception as exc:
            return InputActionResult(
                status="error",
                action="drag",
                screen_coords=(sx1, sy1),
                end_screen_coords=(sx2, sy2),
                model_coords=mc,
                error=str(exc),
                details={"button": btn},
            )

        if aborted_mid_drag or self._abort_state.is_aborted():
            return self._aborted_result("drag")

        return InputActionResult(
            status="ok",
            action="drag",
            screen_coords=(sx1, sy1),
            end_screen_coords=(sx2, sy2),
            model_coords=mc,
            details={
                "button": btn,
                "steps": effective_steps,
                "duration": effective_duration,
            },
        )

    def scroll(
        self,
        x: float,
        y: float,
        dx: int,
        dy: int,
        mapper: CoordinateMapper | None = None,
        approval_granted: bool = False,
    ) -> InputActionResult:
        if self._abort_state.is_aborted():
            return self._aborted_result("scroll")
        if (rl := self._check_rate_limit("scroll")) is not None:
            return rl

        sx, sy = coords.model_to_screen(x, y, mapper=mapper)
        mc = (float(x), float(y))

        if self._dry_run:
            self._last_dry_run_pos = (sx, sy)
            self._record_dry_run(
                f"DRY_RUN scroll screen=({sx}, {sy}) dx={dx} dy={dy}"
            )
            return InputActionResult(
                status="dry_run",
                action="scroll",
                screen_coords=(sx, sy),
                model_coords=mc,
                details={"dx": int(dx), "dy": int(dy)},
            )

        if (
            gate := self._check_live_gate(
                "scroll",
                sx,
                sy,
                model_coords=mc,
                approval_granted=approval_granted,
            )
        ) is not None:
            return gate

        try:
            self._send_events([self._mouse_move_event(sx, sy)], sx=sx, sy=sy)
            if self._abort_state.is_aborted():
                return self._aborted_result("scroll")

            if int(dy) != 0:
                self._send_events(
                    [
                        {
                            "type": "mouse",
                            "dx": 0,
                            "dy": 0,
                            "mouseData": int(dy) * _WHEEL_DELTA,
                            "dwFlags": _MOUSEEVENTF_WHEEL,
                        }
                    ],
                    sx=sx,
                    sy=sy,
                )
            if self._abort_state.is_aborted():
                return self._aborted_result("scroll")

            if int(dx) != 0:
                self._send_events(
                    [
                        {
                            "type": "mouse",
                            "dx": 0,
                            "dy": 0,
                            "mouseData": int(dx) * _WHEEL_DELTA,
                            "dwFlags": _MOUSEEVENTF_HWHEEL,
                        }
                    ],
                    sx=sx,
                    sy=sy,
                )
        except Exception as exc:
            return InputActionResult(
                status="error",
                action="scroll",
                screen_coords=(sx, sy),
                model_coords=mc,
                error=str(exc),
                details={"dx": int(dx), "dy": int(dy)},
            )

        return InputActionResult(
            status="ok",
            action="scroll",
            screen_coords=(sx, sy),
            model_coords=mc,
            details={"dx": int(dx), "dy": int(dy)},
        )

    @staticmethod
    def _split_text_chunks(normalized: str, chunk_size: int) -> list[str]:
        """Split normalized text so newlines form standalone single-character chunks."""
        chunks: list[str] = []
        buf: list[str] = []
        for ch in normalized:
            if ch == "\n":
                if buf:
                    segment = "".join(buf)
                    for i in range(0, len(segment), chunk_size):
                        chunks.append(segment[i : i + chunk_size])
                    buf.clear()
                chunks.append("\n")
            else:
                buf.append(ch)
        if buf:
            segment = "".join(buf)
            for i in range(0, len(segment), chunk_size):
                chunks.append(segment[i : i + chunk_size])
        return chunks

    def _encode_text_chunk(self, chunk: str) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for ch in chunk:
            if ch == "\n":
                events.append(self._key_vk_event(_VK_RETURN, down=True))
                events.append(self._key_vk_event(_VK_RETURN, down=False))
            else:
                raw = ch.encode("utf-16-le")
                for offset in range(0, len(raw), 2):
                    code_unit = int.from_bytes(raw[offset : offset + 2], "little")
                    events.append(self._key_unicode_event(code_unit, down=True))
                    events.append(self._key_unicode_event(code_unit, down=False))
        return events

    def type_text(
        self,
        text: str,
        approval_granted: bool = False,
    ) -> InputActionResult:
        if self._abort_state.is_aborted():
            return self._aborted_result("type_text")
        if (rl := self._check_rate_limit("type_text")) is not None:
            return rl

        normalized = text.replace("\r\n", "\n")
        chunks = self._split_text_chunks(normalized, self._type_chunk_size)

        if self._dry_run:
            self._record_dry_run(
                f"DRY_RUN type_text chars={len(normalized)} chunks={len(chunks)}"
            )
            return InputActionResult(
                status="dry_run",
                action="type_text",
                details={"char_count": len(normalized), "chunks": len(chunks)},
            )

        if (
            gate := self._check_live_gate(
                "type_text",
                None,
                None,
                approval_granted=approval_granted,
            )
        ) is not None:
            return gate

        chunks_sent = 0
        try:
            for idx, chunk in enumerate(chunks):
                if self._abort_state.is_aborted():
                    res = self._aborted_result("type_text")
                    res.details["chunks_sent"] = chunks_sent
                    return res
                events = self._encode_text_chunk(chunk)
                self._send_events(events)
                chunks_sent += 1
                if idx < len(chunks) - 1 and self._type_chunk_delay > 0.0:
                    if self._abort_state.wait(self._type_chunk_delay):
                        res = self._aborted_result("type_text")
                        res.details["chunks_sent"] = chunks_sent
                        return res
        except Exception as exc:
            return InputActionResult(
                status="error",
                action="type_text",
                error=str(exc),
                details={"chunks_sent": chunks_sent, "total_chunks": len(chunks)},
            )

        return InputActionResult(
            status="ok",
            action="type_text",
            details={"char_count": len(normalized), "chunks": len(chunks)},
        )

    def key_combo(
        self,
        combo: str,
        approval_granted: bool = False,
    ) -> InputActionResult:
        if self._abort_state.is_aborted():
            return self._aborted_result("key_combo")
        if (rl := self._check_rate_limit("key_combo")) is not None:
            return rl

        modifiers, main_key = parse_key_combo(combo)
        combo_details = {
            "combo": combo,
            "modifiers": [name for name, _ in modifiers],
            "key": main_key[0] if main_key is not None else None,
        }

        if self._dry_run:
            self._record_dry_run(f"DRY_RUN key_combo combo={combo!r}")
            return InputActionResult(
                status="dry_run",
                action="key_combo",
                details=combo_details,
            )

        if (
            gate := self._check_live_gate(
                "key_combo",
                None,
                None,
                approval_granted=approval_granted,
            )
        ) is not None:
            return gate

        pressed_modifiers: list[tuple[str, int]] = []
        aborted_mid_combo = False

        try:
            try:
                for mod_name, mod_vk in modifiers:
                    if self._abort_state.is_aborted():
                        aborted_mid_combo = True
                        break
                    with self._held_lock:
                        self._held_modifiers.append((mod_name, mod_vk))
                    pressed_modifiers.append((mod_name, mod_vk))
                    self._send_events([self._key_vk_event(mod_vk, down=True)])

                if not aborted_mid_combo and main_key is not None:
                    if self._abort_state.is_aborted():
                        aborted_mid_combo = True
                    else:
                        _, main_vk = main_key
                        self._send_events(
                            [
                                self._key_vk_event(main_vk, down=True),
                                self._key_vk_event(main_vk, down=False),
                            ]
                        )
            finally:
                self._release_modifiers_list(pressed_modifiers)
        except Exception as exc:
            return InputActionResult(
                status="error",
                action="key_combo",
                error=str(exc),
                details=combo_details,
            )

        if aborted_mid_combo or self._abort_state.is_aborted():
            return self._aborted_result("key_combo")

        return InputActionResult(
            status="ok",
            action="key_combo",
            details=combo_details,
        )

    def cursor_position(
        self,
        mapper: CoordinateMapper | None = None,
    ) -> InputActionResult:
        if self._abort_state.is_aborted():
            return self._aborted_result("cursor_position")

        if self._get_cursor_pos_fn is not None:
            sx, sy = self._get_cursor_pos_fn()
        elif self._dry_run:
            if self._last_dry_run_pos is not None:
                sx, sy = self._last_dry_run_pos
            else:
                active = mapper if mapper is not None else coords.get_active_mapper()
                if active.mode == "normalized_1000":
                    cx, cy = 500.0, 500.0
                else:
                    cx, cy = active.model_width / 2.0, active.model_height / 2.0
                sx, sy = coords.model_to_screen(cx, cy, mapper=active)
        else:
            try:
                sx, sy = _win32_get_cursor_pos()
            except Exception as exc:
                return InputActionResult(
                    status="error",
                    action="cursor_position",
                    error=str(exc),
                )

        mx, my = coords.screen_to_model(sx, sy, mapper=mapper)
        return InputActionResult(
            status="dry_run" if self._dry_run else "ok",
            action="cursor_position",
            screen_coords=(int(sx), int(sy)),
            model_coords=(mx, my),
        )


class _UnimplementedPlatformDriver(InputDriver):
    """Shared base for unimplemented non-Windows platform driver stubs."""

    _platform_name: str = "Unknown"
    _hint: str = "not implemented"

    def _not_implemented(self, method_name: str) -> Any:
        raise NotImplementedError(
            f"{self.__class__.__name__}.{method_name} is not implemented on "
            f"{self._platform_name} ({self._hint})."
        )

    def move(
        self,
        x: float,
        y: float,
        mapper: CoordinateMapper | None = None,
        approval_granted: bool = False,
    ) -> InputActionResult:
        return self._not_implemented("move")

    def click(
        self,
        x: float,
        y: float,
        mapper: CoordinateMapper | None = None,
        button: str = "left",
        approval_granted: bool = False,
    ) -> InputActionResult:
        return self._not_implemented("click")

    def double_click(
        self,
        x: float,
        y: float,
        mapper: CoordinateMapper | None = None,
        approval_granted: bool = False,
    ) -> InputActionResult:
        return self._not_implemented("double_click")

    def right_click(
        self,
        x: float,
        y: float,
        mapper: CoordinateMapper | None = None,
        approval_granted: bool = False,
    ) -> InputActionResult:
        return self._not_implemented("right_click")

    def drag(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        mapper: CoordinateMapper | None = None,
        button: str = "left",
        duration: float | None = None,
        steps: int | None = None,
        approval_granted: bool = False,
    ) -> InputActionResult:
        return self._not_implemented("drag")

    def scroll(
        self,
        x: float,
        y: float,
        dx: int,
        dy: int,
        mapper: CoordinateMapper | None = None,
        approval_granted: bool = False,
    ) -> InputActionResult:
        return self._not_implemented("scroll")

    def type_text(
        self,
        text: str,
        approval_granted: bool = False,
    ) -> InputActionResult:
        return self._not_implemented("type_text")

    def key_combo(
        self,
        combo: str,
        approval_granted: bool = False,
    ) -> InputActionResult:
        return self._not_implemented("key_combo")

    def cursor_position(
        self,
        mapper: CoordinateMapper | None = None,
    ) -> InputActionResult:
        return self._not_implemented("cursor_position")


class MacOSInputDriver(_UnimplementedPlatformDriver):
    """Stub input driver for macOS (CGEvent/Quartz support deferred)."""

    _platform_name = "macOS"
    _hint = "Quartz/CGEvent input backend is not implemented"


class LinuxInputDriver(_UnimplementedPlatformDriver):
    """Stub input driver for Linux (X11/Wayland support deferred)."""

    _platform_name = "Linux"
    _hint = "X11/uinput/Wayland input backend is not implemented"


def create_input_driver(
    config: AppConfig,
    abort_state: AbortState,
    **kwargs: Any,
) -> InputDriver:
    """Create the appropriate InputDriver from AppConfig and AbortState."""
    driver_choice = str(kwargs.pop("driver", config.input.driver)).strip().lower()
    if driver_choice == "auto":
        if sys.platform == "win32":
            driver_choice = "windows"
        elif sys.platform == "darwin":
            driver_choice = "macos"
        elif sys.platform.startswith("linux"):
            driver_choice = "linux"
        else:
            raise NotImplementedError(
                f"Unsupported platform {sys.platform!r} for auto input driver selection"
            )

    if driver_choice in ("windows", "win32"):
        options: dict[str, Any] = {
            "dry_run": config.input.dry_run,
            "allow_unapproved": config.input.allow_unapproved,
            "max_actions_per_minute": config.safety.max_actions_per_minute,
            "drag_duration": config.input.drag_duration,
            "drag_steps": config.input.drag_steps,
            "type_chunk_size": config.input.type_chunk_size,
            "type_chunk_delay": config.input.type_chunk_delay,
        }
        options.update(kwargs)
        return WindowsInputDriver(abort_state, **options)

    if driver_choice in ("macos", "darwin"):
        return MacOSInputDriver()

    if driver_choice == "linux":
        return LinuxInputDriver()

    raise ValueError(f"Unsupported input driver: {driver_choice!r}")
