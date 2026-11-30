"""Thread-safe JSONL audit logging with Win32 password-field detection and payload sanitization."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
import threading
from typing import Any, Callable

import psutil
from pydantic import BaseModel

_GWL_STYLE = -16
_ES_PASSWORD = 0x0020
_EM_GETPASSWORDCHAR = 0x00D2
_SMTO_ABORTIFHUNG = 0x0002

_IMAGE_KEY_NAMES: frozenset[str] = frozenset(
    {
        "image",
        "image_base64",
        "image_b64",
        "image_data",
        "screenshot_base64",
        "b64_image",
        "base64",
        "b64",
    }
)

_DATA_LIKE_KEY_NAMES: frozenset[str] = frozenset(
    {
        "data",
        "screenshot",
        "payload",
        "content_base64",
    }
)

_BASE64_IMAGE_PREFIXES: tuple[str, ...] = (
    "data:image/",
    "iVBORw0KGgo",  # PNG
    "/9j/",         # JPEG
    "UklGR",        # WEBP
    "R0lGOD",       # GIF
)

_PURE_BASE64_RE = re.compile(r"^[A-Za-z0-9+/=\r\n]+$")

_KEYWORD_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"1password", re.IGNORECASE), "1password"),
    (re.compile(r"bitwarden", re.IGNORECASE), "bitwarden"),
    (re.compile(r"keepass", re.IGNORECASE), "keepass"),
    (re.compile(r"lastpass", re.IGNORECASE), "lastpass"),
    (re.compile(r"dashlane", re.IGNORECASE), "dashlane"),
    (re.compile(r"keychain", re.IGNORECASE), "keychain"),
    (re.compile(r"windows\s+security", re.IGNORECASE), "windows security"),
    (re.compile(r"passcode", re.IGNORECASE), "passcode"),
    (re.compile(r"passphrase", re.IGNORECASE), "passphrase"),
    (re.compile(r"password", re.IGNORECASE), "password"),
    (re.compile(r"credential", re.IGNORECASE), "credential"),
    (re.compile(r"authenticate", re.IGNORECASE), "authenticate"),
    (re.compile(r"(?<![a-z])log\s+in(?![a-z])", re.IGNORECASE), "log in"),
    (re.compile(r"(?<![a-z])sign\s+in(?![a-z])", re.IGNORECASE), "sign in"),
    (re.compile(r"signin", re.IGNORECASE), "signin"),
    (re.compile(r"login", re.IGNORECASE), "login"),
    (re.compile(r"unlock", re.IGNORECASE), "unlock"),
    (re.compile(r"vault", re.IGNORECASE), "vault"),
    (re.compile(r"(?<![a-z])sudo(?![a-z])", re.IGNORECASE), "sudo"),
    (re.compile(r"(?<![a-z])uac(?![a-z])", re.IGNORECASE), "uac"),
    (re.compile(r"(?<![a-zA-Z])pin(?![a-zA-Z])", re.IGNORECASE), "pin"),
    (re.compile(r"(?<![a-zA-Z])Pin(?=[A-Z0-9_])"), "pin"),
)

_SECRET_TEXT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bghp_[A-Za-z0-9_]*"), "secret_token:ghp_"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]*"), "secret_token:github_pat_"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]*"), "secret_token:sk-"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "secret_token:AKIA"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"), "secret_token:AIza"),
    (re.compile(r"-----BEGIN .*PRIVATE KEY-----"), "secret_token:private_key"),
)


class FocusedFieldInfo(BaseModel):
    """Metadata describing the currently focused OS window and control."""

    window_title: str = ""
    process_name: str = ""
    control_class: str = ""
    control_text: str = ""
    has_password_style: bool = False
    password_char_code: int = 0


class AuditEntry(BaseModel):
    """Single structured JSONL audit record."""

    timestamp: str
    app: str | None
    tool: str
    args: dict[str, Any]
    result: dict[str, Any]
    redacted: bool = False
    redaction_reason: str | None = None


def detect_password_context(
    focused: FocusedFieldInfo | None,
    text: str | None = None,
) -> tuple[bool, str | None]:
    """Return ``(True, reason)`` if focused metadata or text indicates a secret/password."""
    if focused is not None:
        if focused.has_password_style:
            return True, "es_password_style"
        if focused.password_char_code != 0:
            return True, f"password_char_code:{focused.password_char_code}"

        fields_to_check = (
            ("window_title", focused.window_title),
            ("process_name", focused.process_name),
            ("control_class", focused.control_class),
            ("control_text", focused.control_text),
        )
        for field_name, field_value in fields_to_check:
            if not field_value:
                continue
            for pattern, label in _KEYWORD_PATTERNS:
                if pattern.search(field_value):
                    return True, f"{field_name}:{label}"

    if text:
        for pattern, reason in _SECRET_TEXT_PATTERNS:
            if pattern.search(text):
                return True, reason

    return False, None


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class _GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hwndActive", wintypes.HWND),
        ("hwndFocus", wintypes.HWND),
        ("hwndCapture", wintypes.HWND),
        ("hwndMenuOwner", wintypes.HWND),
        ("hwndMoveSize", wintypes.HWND),
        ("hwndCaret", wintypes.HWND),
        ("rcCaret", _RECT),
    ]


def _get_window_text(user32: Any, hwnd: int) -> str:
    length = int(user32.GetWindowTextLengthW(hwnd))
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    copied = int(user32.GetWindowTextW(hwnd, buf, length + 1))
    return buf.value[:copied] if copied > 0 else ""


def _get_class_name(user32: Any, hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    copied = int(user32.GetClassNameW(hwnd, buf, 256))
    return buf.value[:copied] if copied > 0 else ""


def inspect_focused_field_windows() -> FocusedFieldInfo:
    """Best-effort Win32 inspection of the foreground window and focused control."""
    if sys.platform != "win32":
        return FocusedFieldInfo()

    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)

        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND

        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int

        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int

        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetClassNameW.restype = ctypes.c_int

        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD

        user32.GetGUIThreadInfo.argtypes = [
            wintypes.DWORD,
            ctypes.POINTER(_GUITHREADINFO),
        ]
        user32.GetGUIThreadInfo.restype = wintypes.BOOL

        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = wintypes.LONG

        user32.SendMessageTimeoutW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        user32.SendMessageTimeoutW.restype = wintypes.LPARAM

        hwnd_fg = int(user32.GetForegroundWindow() or 0)
        if not hwnd_fg:
            return FocusedFieldInfo()

        window_title = _get_window_text(user32, hwnd_fg)

        pid = wintypes.DWORD(0)
        tid = int(user32.GetWindowThreadProcessId(hwnd_fg, ctypes.byref(pid)) or 0)

        process_name = ""
        if pid.value:
            try:
                process_name = psutil.Process(int(pid.value)).name()
            except (psutil.Error, OSError):
                process_name = ""

        hwnd_focus = 0
        if tid:
            gui_info = _GUITHREADINFO()
            gui_info.cbSize = ctypes.sizeof(_GUITHREADINFO)
            if user32.GetGUIThreadInfo(tid, ctypes.byref(gui_info)):
                hwnd_focus = int(gui_info.hwndFocus or 0)

        hwnd_target = hwnd_focus or hwnd_fg
        control_class = _get_class_name(user32, hwnd_target)

        has_password_style = False
        password_char_code = 0
        control_text = ""

        if hwnd_focus:
            style = int(user32.GetWindowLongW(hwnd_focus, _GWL_STYLE))
            has_password_style = bool(style & _ES_PASSWORD)

            pw_result = ctypes.c_size_t(0)
            ok = user32.SendMessageTimeoutW(
                hwnd_focus,
                _EM_GETPASSWORDCHAR,
                0,
                0,
                _SMTO_ABORTIFHUNG,
                100,
                ctypes.byref(pw_result),
            )
            if ok:
                password_char_code = int(pw_result.value)

            if not has_password_style and password_char_code == 0 and hwnd_focus != hwnd_fg:
                control_text = _get_window_text(user32, hwnd_focus)

        return FocusedFieldInfo(
            window_title=window_title,
            process_name=process_name,
            control_class=control_class,
            control_text=control_text,
            has_password_style=has_password_style,
            password_char_code=password_char_code,
        )
    except Exception:
        return FocusedFieldInfo()


def _looks_like_base64_image(value: str, *, key_hint: str | None = None, is_image_item: bool = False) -> bool:
    if is_image_item:
        return True
    if value.startswith("data:image/") and ";base64," in value:
        return True
    lowered_key = key_hint.lower() if key_hint else ""
    if lowered_key in _IMAGE_KEY_NAMES:
        return True
    if any(value.startswith(prefix) for prefix in _BASE64_IMAGE_PREFIXES[1:]):
        return len(value) >= 16 and bool(_PURE_BASE64_RE.fullmatch(value))
    if lowered_key in _DATA_LIKE_KEY_NAMES and len(value) >= 128:
        return bool(_PURE_BASE64_RE.fullmatch(value))
    if len(value) >= 512 and bool(_PURE_BASE64_RE.fullmatch(value)):
        return True
    return False


def _sanitize_value(value: Any, *, key_hint: str | None = None, is_image_item: bool = False) -> Any:
    if isinstance(value, (bytes, bytearray)):
        return f"[BYTES_OMITTED: len={len(value)}]"
    if isinstance(value, str):
        if _looks_like_base64_image(value, key_hint=key_hint, is_image_item=is_image_item):
            return f"[BASE64_IMAGE_STRIPPED: len={len(value)}]"
        return value
    if isinstance(value, BaseModel):
        return _sanitize_value(value.model_dump(mode="json"))
    if isinstance(value, dict):
        dict_is_image = value.get("type") == "image"
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            sanitized[key_str] = _sanitize_value(
                v,
                key_hint=key_str,
                is_image_item=(dict_is_image and key_str == "data"),
            )
        return sanitized
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item) for item in value]
    return value


def _scrub_secret_from_value(value: Any, secret: str, replacement: str) -> Any:
    if not secret:
        return value
    if isinstance(value, str):
        if value == secret:
            return replacement
        if len(secret) >= 3 and secret in value:
            return value.replace(secret, replacement)
        return value
    if isinstance(value, dict):
        return {k: _scrub_secret_from_value(v, secret, replacement) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_secret_from_value(item, secret, replacement) for item in value]
    return value


class AuditLogger:
    """Thread-safe JSONL audit logger with secret redaction and image payload stripping."""

    def __init__(
        self,
        log_path: Path | str,
        *,
        focused_field_fn: Callable[[], FocusedFieldInfo] | None = None,
    ) -> None:
        self.log_path: Path = Path(log_path)
        self._focused_field_fn: Callable[[], FocusedFieldInfo] = (
            focused_field_fn if focused_field_fn is not None else inspect_focused_field_windows
        )
        self._lock = threading.Lock()

    def _safe_inspect_focused(self) -> FocusedFieldInfo:
        try:
            info = self._focused_field_fn()
            return info if isinstance(info, FocusedFieldInfo) else FocusedFieldInfo()
        except Exception:
            return FocusedFieldInfo()

    def log_action(
        self,
        *,
        tool: str,
        app: str | None,
        args: dict[str, Any],
        result: dict[str, Any],
        focused_override: FocusedFieldInfo | None = None,
    ) -> AuditEntry:
        """Sanitize, optionally redact secrets, append to JSONL, flush, and return the entry."""
        sanitized_args: dict[str, Any] = _sanitize_value(dict(args))
        sanitized_result: dict[str, Any] = _sanitize_value(dict(result))

        redacted = False
        redaction_reason: str | None = None

        payload_items: list[tuple[str, str]] = []

        if tool == "type_text":
            candidate = args.get("text")
            if isinstance(candidate, str):
                payload_items.append(("text", candidate))
        elif tool == "key":
            for k in ("combo", "key"):
                candidate = args.get(k)
                if isinstance(candidate, str) and len(candidate) == 1 and candidate.isprintable():
                    payload_items.append((k, candidate))
                    break
        elif tool == "batch":
            raw_actions = sanitized_args.get("actions")
            if isinstance(raw_actions, list):
                for idx, step in enumerate(raw_actions):
                    if not isinstance(step, dict):
                        continue
                    act = step.get("action")
                    if act == "type_text" and isinstance(step.get("text"), str):
                        payload_items.append((f"actions:{idx}:text", step["text"]))
                    elif act == "key":
                        combo_val = step.get("combo")
                        if isinstance(combo_val, str) and len(combo_val) == 1 and combo_val.isprintable():
                            payload_items.append((f"actions:{idx}:combo", combo_val))

        if payload_items:
            focused = (
                focused_override
                if focused_override is not None
                else self._safe_inspect_focused()
            )
            for payload_key, payload_val in payload_items:
                is_sensitive, reason = detect_password_context(focused, text=payload_val)
                if is_sensitive:
                    replacement = f"[REDACTED: len={len(payload_val)}]"
                    if payload_key.startswith("actions:"):
                        _, idx_str, leaf = payload_key.split(":", 2)
                        sanitized_args["actions"][int(idx_str)][leaf] = replacement
                    else:
                        sanitized_args[payload_key] = replacement
                    sanitized_result = _scrub_secret_from_value(
                        sanitized_result,
                        payload_val,
                        replacement,
                    )
                    redacted = True
                    if redaction_reason is None:
                        redaction_reason = reason

        entry = AuditEntry(
            timestamp=datetime.now(timezone.utc).isoformat(),
            app=app,
            tool=tool,
            args=sanitized_args,
            result=sanitized_result,
            redacted=redacted,
            redaction_reason=redaction_reason,
        )

        line = json.dumps(entry.model_dump(mode="json"), separators=(",", ":"), default=str) + "\n"
        with self._lock:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()

        return entry

    def read_entries(self) -> list[AuditEntry]:
        """Read and validate all audit entries currently persisted in the JSONL file."""
        with self._lock:
            if not self.log_path.exists():
                return []
            entries: list[AuditEntry] = []
            with self.log_path.open("r", encoding="utf-8") as fh:
                for raw_line in fh:
                    stripped = raw_line.strip()
                    if not stripped:
                        continue
                    entries.append(AuditEntry.model_validate_json(stripped))
            return entries
