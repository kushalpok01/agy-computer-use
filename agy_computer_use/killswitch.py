"""Thread-safe emergency abort state, hardware input release, and global kill-switch."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import logging
from pathlib import Path
import secrets
import sys
import threading
from typing import Any, Callable

from pynput import keyboard as pynput_keyboard

logger = logging.getLogger(__name__)

# Win32 SendInput constants
_INPUT_MOUSE = 0
_INPUT_KEYBOARD = 1

_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002

_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_MIDDLEUP = 0x0040

# Win32 Virtual-Key codes for modifier release
_VK_SHIFT = 0x10
_VK_CONTROL = 0x11
_VK_MENU = 0x12
_VK_ESCAPE = 0x1B
_VK_LWIN = 0x5B
_VK_RWIN = 0x5C
_VK_LSHIFT = 0xA0
_VK_RSHIFT = 0xA1
_VK_LCONTROL = 0xA2
_VK_RCONTROL = 0xA3
_VK_LMENU = 0xA4
_VK_RMENU = 0xA5

_MODIFIER_RELEASE_KEYS: tuple[tuple[str, int, int], ...] = (
    ("Ctrl", _VK_CONTROL, _KEYEVENTF_KEYUP),
    ("LCtrl", _VK_LCONTROL, _KEYEVENTF_KEYUP),
    ("RCtrl", _VK_RCONTROL, _KEYEVENTF_EXTENDEDKEY | _KEYEVENTF_KEYUP),
    ("Shift", _VK_SHIFT, _KEYEVENTF_KEYUP),
    ("LShift", _VK_LSHIFT, _KEYEVENTF_KEYUP),
    ("RShift", _VK_RSHIFT, _KEYEVENTF_KEYUP),
    ("Alt", _VK_MENU, _KEYEVENTF_KEYUP),
    ("LAlt", _VK_LMENU, _KEYEVENTF_KEYUP),
    ("RAlt", _VK_RMENU, _KEYEVENTF_EXTENDEDKEY | _KEYEVENTF_KEYUP),
    ("LWin", _VK_LWIN, _KEYEVENTF_EXTENDEDKEY | _KEYEVENTF_KEYUP),
    ("RWin", _VK_RWIN, _KEYEVENTF_EXTENDEDKEY | _KEYEVENTF_KEYUP),
)

_MOUSE_RELEASE_BUTTONS: tuple[tuple[str, int], ...] = (
    ("Left", _MOUSEEVENTF_LEFTUP),
    ("Right", _MOUSEEVENTF_RIGHTUP),
    ("Middle", _MOUSEEVENTF_MIDDLEUP),
)

_KEY_NAME_ALIASES: dict[str, str] = {
    "ctrl": "ctrl",
    "ctrl_l": "ctrl",
    "ctrl_r": "ctrl",
    "control": "ctrl",
    "lctrl": "ctrl",
    "rctrl": "ctrl",
    "shift": "shift",
    "shift_l": "shift",
    "shift_r": "shift",
    "lshift": "shift",
    "rshift": "shift",
    "alt": "alt",
    "alt_l": "alt",
    "alt_r": "alt",
    "alt_gr": "alt",
    "lalt": "alt",
    "ralt": "alt",
    "cmd": "win",
    "cmd_l": "win",
    "cmd_r": "win",
    "win": "win",
    "lwin": "win",
    "rwin": "win",
    "super": "win",
    "meta": "win",
    "esc": "esc",
    "escape": "esc",
}

_VK_TO_CANONICAL_NAME: dict[int, str] = {
    _VK_SHIFT: "shift",
    _VK_LSHIFT: "shift",
    _VK_RSHIFT: "shift",
    _VK_CONTROL: "ctrl",
    _VK_LCONTROL: "ctrl",
    _VK_RCONTROL: "ctrl",
    _VK_MENU: "alt",
    _VK_LMENU: "alt",
    _VK_RMENU: "alt",
    _VK_LWIN: "win",
    _VK_RWIN: "win",
    _VK_ESCAPE: "esc",
}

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


class AbortedByUserError(RuntimeError):
    """Raised when an operation encounters an active user abort."""


class AbortState:
    """Thread-safe emergency abort latch with release callbacks and authorized reset."""

    def __init__(self, reset_token_file: Path | str | None = None) -> None:
        self._lock = threading.RLock()
        self._event = threading.Event()
        self._aborted_at: str | None = None
        self._reason: str | None = None
        self._source: str | None = None
        self._release_callbacks: list[Callable[[], None]] = []
        self._internal_reset_token = secrets.token_hex(16)

        if reset_token_file is not None and str(reset_token_file).strip():
            self._reset_token_file: Path | None = Path(reset_token_file)
        else:
            self._reset_token_file = None

    def __repr__(self) -> str:
        return f"AbortState(aborted={self.is_aborted()})"

    @property
    def event(self) -> threading.Event:
        """Underlying synchronization event set while aborted."""
        return self._event

    def is_aborted(self) -> bool:
        """Return True when the abort latch is active."""
        return self._event.is_set()

    def abort(self, reason: str = "kill_switch", source: str = "hotkey") -> bool:
        """Trip the abort latch, invoke release callbacks, and return True if newly aborted."""
        with self._lock:
            if self._event.is_set():
                return False
            aborted_at = datetime.now(timezone.utc).isoformat()
            self._aborted_at = aborted_at
            self._reason = reason
            self._source = source
            self._event.set()
            callbacks = list(self._release_callbacks)

        logger.warning(
            "AbortState triggered: reason=%s source=%s aborted_at=%s",
            reason,
            source,
            aborted_at,
        )

        for callback in callbacks:
            try:
                callback()
            except Exception:
                logger.exception("Release callback raised an unexpected error during abort")

        return True

    def wait(self, timeout: float) -> bool:
        """Wait up to timeout seconds, waking immediately if aborted."""
        return self._event.wait(timeout=timeout)

    def check(self) -> None:
        """Raise AbortedByUserError if the abort latch is active."""
        if not self._event.is_set():
            return
        with self._lock:
            reason = self._reason
            source = self._source
            aborted_at = self._aborted_at
        raise AbortedByUserError(
            f"Operation aborted by user (reason={reason}, source={source}, aborted_at={aborted_at})"
        )

    def aborted_result(self) -> dict[str, Any]:
        """Return structured abort metadata suitable for tool responses."""
        with self._lock:
            return {
                "status": "aborted_by_user",
                "reason": self._reason,
                "source": self._source,
                "aborted_at": self._aborted_at,
            }

    def _is_reset_token_valid(self, confirmation_token: str | None) -> bool:
        if not confirmation_token:
            return False
        if self._reset_token_file is not None:
            try:
                if not self._reset_token_file.is_file():
                    return False
                expected = self._reset_token_file.read_text(encoding="utf-8").strip()
            except OSError:
                return False
            if not expected:
                return False
            return secrets.compare_digest(confirmation_token, expected)
        return secrets.compare_digest(confirmation_token, self._internal_reset_token)

    def reset(
        self,
        *,
        authorized: bool = False,
        confirmation_token: str | None = None,
    ) -> None:
        """Clear abort state only when explicitly authorized or given a valid reset token."""
        with self._lock:
            if not authorized and not self._is_reset_token_valid(confirmation_token):
                raise PermissionError(
                    "Resetting AbortState requires authorized=True or a valid confirmation_token"
                )
            previous_reason = self._reason
            previous_source = self._source
            self._event.clear()
            self._aborted_at = None
            self._reason = None
            self._source = None

        logger.info(
            "AbortState reset (authorized=%s, previous_reason=%s, previous_source=%s)",
            authorized,
            previous_reason,
            previous_source,
        )

    def register_release_callback(self, cb: Callable[[], None]) -> None:
        """Register a callback invoked when abort() transitions from clear to active."""
        with self._lock:
            if cb not in self._release_callbacks:
                self._release_callbacks.append(cb)

    def unregister_release_callback(self, cb: Callable[[], None]) -> None:
        """Unregister a previously registered release callback."""
        with self._lock:
            try:
                self._release_callbacks.remove(cb)
            except ValueError:
                pass


def release_all_inputs_windows(*, send_hardware_events: bool = False) -> list[str]:
    """Release modifier keys and mouse buttons; optionally emit Win32 SendInput events."""
    released_names = [name for name, _, _ in _MODIFIER_RELEASE_KEYS] + [
        name for name, _ in _MOUSE_RELEASE_BUTTONS
    ]

    if sys.platform == "win32" and send_hardware_events:
        events: list[_INPUT] = []
        for _, vk, flags in _MODIFIER_RELEASE_KEYS:
            events.append(
                _INPUT(
                    type=_INPUT_KEYBOARD,
                    ki=_KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0),
                )
            )
        for _, mouse_flag in _MOUSE_RELEASE_BUTTONS:
            events.append(
                _INPUT(
                    type=_INPUT_MOUSE,
                    mi=_MOUSEINPUT(
                        dx=0,
                        dy=0,
                        mouseData=0,
                        dwFlags=mouse_flag,
                        time=0,
                        dwExtraInfo=0,
                    ),
                )
            )

        input_array = (_INPUT * len(events))(*events)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        send_input = user32.SendInput
        send_input.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
        send_input.restype = wintypes.UINT
        sent = send_input(len(events), input_array, ctypes.sizeof(_INPUT))
        if sent != len(events):
            err = ctypes.get_last_error()
            logger.warning(
                "SendInput released %d/%d inputs (last_error=%s): %s",
                sent,
                len(events),
                err,
                released_names,
            )
        else:
            logger.info("Released hardware inputs via SendInput: %s", released_names)
    else:
        logger.info(
            "Dry-run release_all_inputs_windows (platform=%s, send_hardware_events=%s): %s",
            sys.platform,
            send_hardware_events,
            released_names,
        )

    return released_names


def _normalize_key_token(token: str) -> str:
    cleaned = token.strip().lower()
    return _KEY_NAME_ALIASES.get(cleaned, cleaned)


def _parse_combo(combo: str) -> frozenset[str]:
    parts = [_normalize_key_token(part) for part in combo.split("+") if part.strip()]
    return frozenset(part for part in parts if part)


def normalize_pynput_key(key: Any) -> str | None:
    """Normalize a pynput Key, KeyCode, or compatible mock object to a canonical key name."""
    if key is None:
        return None
    if isinstance(key, str):
        normalized = _normalize_key_token(key)
        return normalized or None

    # Handle Key enum members (e.g., Key.esc, Key.ctrl_l, Key.shift_r, Key.cmd)
    name = getattr(key, "name", None)
    if isinstance(name, str) and name.strip():
        return _normalize_key_token(name)

    # Check virtual-key code BEFORE char to avoid Windows Ctrl+Shift+<letter>
    # control-character quirk (e.g., KeyCode(vk=81, char='\x11') -> 'q').
    vk = getattr(key, "vk", None)
    if isinstance(vk, int):
        if 0x41 <= vk <= 0x5A:  # A-Z
            return chr(vk).lower()
        if 0x30 <= vk <= 0x39:  # 0-9
            return chr(vk)
        if 0x70 <= vk <= 0x87:  # F1-F24
            return f"f{vk - 0x6F}"
        if vk in _VK_TO_CANONICAL_NAME:
            return _VK_TO_CANONICAL_NAME[vk]

    char = getattr(key, "char", None)
    if isinstance(char, str) and len(char) > 0:
        if len(char) == 1:
            code = ord(char)
            if code == 0x1B:
                return "esc"
            if 1 <= code <= 26:
                return chr(code + 96)
        return _normalize_key_token(char)

    return None


class KillSwitch:
    """Global keyboard kill-switch listener wired to an AbortState."""

    def __init__(
        self,
        abort_state: AbortState,
        primary_key: str = "esc",
        secondary_combo: str = "ctrl+shift+q",
        release_hardware_inputs: bool = False,
        listener_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._abort_state = abort_state
        self._primary_key = primary_key
        self._secondary_combo_str = secondary_combo
        self._primary_combo = _parse_combo(primary_key)
        self._secondary_combo = _parse_combo(secondary_combo)
        self._release_hardware_inputs = release_hardware_inputs
        self._listener_factory = listener_factory

        self._lock = threading.RLock()
        self._pressed_keys: set[str] = set()
        self._listener: Any | None = None

        self._release_callback = self._on_abort_release
        self._abort_state.register_release_callback(self._release_callback)

    def _on_abort_release(self) -> None:
        release_all_inputs_windows(send_hardware_events=self._release_hardware_inputs)

    @property
    def pressed_keys(self) -> frozenset[str]:
        """Snapshot of currently tracked pressed canonical keys."""
        with self._lock:
            return frozenset(self._pressed_keys)

    def handle_key_press(self, key: Any) -> None:
        """Process a key-press event and trigger AbortState on configured hotkeys."""
        normalized = normalize_pynput_key(key)
        if not normalized:
            return

        trigger_source: str | None = None
        with self._lock:
            self._pressed_keys.add(normalized)
            if self._primary_combo and self._primary_combo.issubset(self._pressed_keys):
                trigger_source = f"hotkey:{self._primary_key}"
            elif self._secondary_combo and self._secondary_combo.issubset(self._pressed_keys):
                trigger_source = f"hotkey:{self._secondary_combo_str}"

        if trigger_source is not None:
            self._abort_state.abort(reason="kill_switch", source=trigger_source)

    def handle_key_release(self, key: Any) -> None:
        """Process a key-release event and update pressed key tracking."""
        normalized = normalize_pynput_key(key)
        if not normalized:
            return
        with self._lock:
            self._pressed_keys.discard(normalized)

    def start(self) -> None:
        """Start the keyboard listener daemon thread if not already running."""
        with self._lock:
            if self._listener is not None:
                is_alive = getattr(self._listener, "is_alive", None)
                if callable(is_alive) and is_alive():
                    return
                if getattr(self._listener, "running", False):
                    return

            factory = self._listener_factory or pynput_keyboard.Listener
            listener = factory(
                on_press=self.handle_key_press,
                on_release=self.handle_key_release,
            )
            if hasattr(listener, "daemon"):
                try:
                    listener.daemon = True
                except (AttributeError, RuntimeError):
                    pass
            listener.start()
            self._listener = listener

    def stop(self) -> None:
        """Stop the keyboard listener thread and clear tracked keys."""
        with self._lock:
            listener = self._listener
            self._listener = None
            self._pressed_keys.clear()

        if listener is None:
            return

        stop_fn = getattr(listener, "stop", None)
        if callable(stop_fn):
            stop_fn()

        join_fn = getattr(listener, "join", None)
        if callable(join_fn):
            try:
                join_fn(timeout=1.0)
            except TypeError:
                join_fn()

    def __enter__(self) -> KillSwitch:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.stop()
