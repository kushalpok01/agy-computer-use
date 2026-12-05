"""Per-app session approval policy, native confirmation dialogs, and window isolation."""

from __future__ import annotations

from collections import deque
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import logging
import os
import sys
import threading
import time
from typing import Any, Callable, Literal, Sequence

import psutil
from pydantic import BaseModel, ConfigDict

from agy_computer_use.capture import WindowRect, get_current_desktop_name

if sys.platform == "win32":
    import win32gui
else:  # pragma: no cover - non-Windows fallback
    win32gui = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

ApprovalTier = Literal["unapproved", "view_only", "click_only", "full"]
GrantedTier = Literal["view_only", "click_only", "full"]
AppCategory = Literal[
    "always_excluded",
    "browser",
    "finance",
    "terminal",
    "ide",
    "file_manager",
    "system_settings",
    "general",
]

TIER_RANK: dict[ApprovalTier, int] = {
    "unapproved": 0,
    "view_only": 1,
    "click_only": 2,
    "full": 3,
}

_GRANTED_TIERS: frozenset[str] = frozenset({"view_only", "click_only", "full"})

_HARDCODED_ALWAYS_EXCLUDED: frozenset[str] = frozenset({"antigravity", "agy"})

NEVER_EXCLUDE_SHELL_PROCESSES: frozenset[str] = frozenset(
    {
        "explorer",
        "services",
        "winlogon",
        "dwm",
        "csrss",
        "smss",
        "wininit",
        "lsass",
        "svchost",
        "system",
        "system idle process",
        "registry",
        "fontdrvhost",
        "sihost",
        "taskhostw",
        "shellexperiencehost",
        "startmenuexperiencehost",
        "searchhost",
        "runtimebroker",
        "userinit",
    }
)

_EXPECTED_RUNTIME_HOSTS: frozenset[str] = frozenset({"python", "pythonw", "py", "uv"})

_BROWSER_APPS: frozenset[str] = frozenset(
    {
        "chrome",
        "msedge",
        "firefox",
        "brave",
        "opera",
        "vivaldi",
        "arc",
        "safari",
        "iexplore",
        "chromium",
        "waterfox",
        "tor",
    }
)

_FINANCE_APPS: frozenset[str] = frozenset(
    {
        "thinkorswim",
        "tws",
        "ibgateway",
        "metatrader",
        "mt4",
        "mt5",
        "terminal64",
        "ninjatrader",
        "tradingview",
        "coinbase",
        "binance",
        "robinhood",
        "fidelity",
        "schwab",
        "etrade",
        "quicken",
        "quickbooks",
        "gnucash",
        "ledger live",
        "trezor",
    }
)

_TERMINAL_APPS: frozenset[str] = frozenset(
    {
        "windowsterminal",
        "wt",
        "cmd",
        "powershell",
        "pwsh",
        "conhost",
        "mintty",
        "alacritty",
        "wezterm-gui",
        "kitty",
        "iterm2",
        "hyper",
        "tabby",
        "warp",
    }
)

_IDE_APPS: frozenset[str] = frozenset(
    {
        "code",
        "code-insiders",
        "cursor",
        "windsurf",
        "pycharm64",
        "idea64",
        "webstorm64",
        "clion64",
        "goland64",
        "rider64",
        "devenv",
        "sublime_text",
        "zed",
        "neovide",
        "emacs",
        "eclipse",
    }
)

_FILE_MANAGER_APPS: frozenset[str] = frozenset(
    {
        "explorer",
        "totalcmd",
        "totalcmd64",
        "doublecmd",
        "dopus",
        "files",
        "onecommander",
        "finder",
        "nautilus",
        "dolphin",
        "thunar",
    }
)

_SYSTEM_SETTINGS_APPS: frozenset[str] = frozenset(
    {
        "systemsettings",
        "control",
        "mmc",
        "regedit",
        "taskmgr",
        "services",
        "gpedit",
        "msconfig",
        "secpol",
        "perfmon",
        "compmgmt",
        "diskmgmt",
        "devmgmt",
    }
)

_CATEGORY_POLICY: tuple[tuple[frozenset[str], AppCategory, ApprovalTier, bool], ...] = (
    (_BROWSER_APPS, "browser", "full", True),
    (_FINANCE_APPS, "finance", "view_only", False),
    (_TERMINAL_APPS, "terminal", "click_only", True),
    (_IDE_APPS, "ide", "click_only", True),
    (_FILE_MANAGER_APPS, "file_manager", "full", True),
    (_SYSTEM_SETTINGS_APPS, "system_settings", "full", True),
)

_ACTION_REQUIRED_TIERS: dict[str, GrantedTier] = {
    "screenshot": "view_only",
    "zoom": "view_only",
    "cursor_position": "view_only",
    "wait": "view_only",
    "click": "click_only",
    "double_click": "click_only",
    "right_click": "click_only",
    "mouse_move": "click_only",
    "drag": "click_only",
    "scroll": "click_only",
    "type_text": "full",
    "key": "full",
}

_CATEGORY_WARNINGS: dict[AppCategory, str] = {
    "browser": (
        "HIGH-RISK WARNING (Browser): Granting interactive access allows the agent to "
        "click links, navigate pages, and interact with logged-in browser sessions. "
        "Do not approve on banking, password manager, or sensitive account tabs."
    ),
    "terminal": (
        "HIGH-RISK WARNING (Terminal): Granting access allows the agent to interact "
        "with a command shell where arbitrary commands could be triggered. "
        "Keyboard typing remains blocked by policy."
    ),
    "ide": (
        "HIGH-RISK WARNING (IDE / Editor): Granting access allows the agent to click "
        "controls inside an editor or integrated workspace that can run tasks or "
        "modify source files. Keyboard typing remains blocked by policy."
    ),
    "file_manager": (
        "HIGH-RISK WARNING (File Manager): Granting access allows the agent to "
        "navigate, rename, move, or delete files and folders on this computer."
    ),
    "system_settings": (
        "HIGH-RISK WARNING (System Settings / Admin Tool): Granting access allows the "
        "agent to inspect or alter OS configuration, registry, services, or system state."
    ),
}

_TIER_DESCRIPTIONS: dict[GrantedTier, str] = {
    "view_only": "View screenshots and zoomed regions only (no mouse or keyboard input).",
    "click_only": "View screenshots plus mouse movement, clicks, drags, and scrolling (no keyboard typing).",
    "full": "View screenshots plus full mouse and keyboard input.",
}

_MB_YESNO = 0x00000004
_MB_ICONWARNING = 0x00000030
_MB_TOPMOST = 0x00040000
_MB_SETFOREGROUND = 0x00010000
_MB_DEFBUTTON2 = 0x00000100
_IDYES = 6

_SW_HIDE = 0
_SW_SHOWNOACTIVATE = 4

DATA_CLASSIFICATION_UNTRUSTED = "untrusted_screen_content"


class ApprovalRecord(BaseModel):
    """Immutable session-only approval record for a single normalized application."""

    model_config = ConfigDict(frozen=True)

    app_key: str
    app_name: str
    tier: GrantedTier
    category: AppCategory
    approved_at: str
    approved_via: str = "native_dialog"


class ApprovalPrompt(BaseModel):
    """Prompt payload presented to the user via the native confirmation dialog."""

    model_config = ConfigDict(frozen=True)

    app_key: str
    app_name: str
    requested_tier: GrantedTier
    category: AppCategory
    title: str
    message: str
    has_extra_warning: bool
    warning_text: str | None = None


class ApprovalDecision(BaseModel):
    """Structured result of an approval check or access request."""

    allowed: bool
    status: Literal[
        "approved",
        "denied",
        "policy_blocked",
        "always_excluded",
        "tier_insufficient",
        "no_target_window",
        "prompt_throttled",
    ]
    app_key: str
    app_name: str
    current_tier: ApprovalTier
    required_tier: ApprovalTier
    category: AppCategory
    reason: str
    record: ApprovalRecord | None = None
    prompted: bool = False


def normalize_app_name(name: str) -> str:
    """Return canonical lowercase app key with whitespace trimmed and trailing .exe removed."""
    key = name.strip().lower()
    if key.endswith(".exe"):
        key = key[:-4]
    return key


def _is_antigravity_host_key(app_key: str) -> bool:
    """Return True for Antigravity/agy host or language_server* processes."""
    return app_key in _HARDCODED_ALWAYS_EXCLUDED or app_key.startswith("language_server")


def _is_terminal_host_key(app_key: str) -> bool:
    """Return True for known terminal host processes (excluding OS shell processes)."""
    if app_key in NEVER_EXCLUDE_SHELL_PROCESSES:
        return False
    return app_key in _TERMINAL_APPS or app_key == "openconsole"


def _is_expected_host_key(app_key: str) -> bool:
    """Return True when app_key belongs to the expected MCP server/host runtime set."""
    return (
        app_key in _EXPECTED_RUNTIME_HOSTS
        or _is_antigravity_host_key(app_key)
        or _is_terminal_host_key(app_key)
    )


def get_self_ancestor_chain() -> list[tuple[int, str]]:
    """Return [(own_pid, own_name), (parent1_pid, parent1_name), ...] using psutil."""
    own_pid = os.getpid()
    fallback_name = os.path.basename(sys.executable) or "python"
    chain: list[tuple[int, str]] = []
    try:
        proc = psutil.Process(own_pid)
        try:
            own_name = proc.name()
        except (psutil.Error, OSError):
            own_name = fallback_name
        chain.append((own_pid, own_name))
        for parent in proc.parents():
            try:
                parent_name = parent.name()
            except (psutil.Error, OSError):
                parent_name = ""
            chain.append((parent.pid, parent_name))
    except (psutil.Error, OSError):
        if not chain:
            chain.append((own_pid, fallback_name))
    return chain


def select_excluded_ancestor_entries(
    chain: Sequence[tuple[int, str]] | None = None,
) -> list[dict[str, Any]]:
    """Select only the safe host ancestor prefix to exclude, never OS shell processes."""
    raw_chain = get_self_ancestor_chain() if chain is None else list(chain)
    if not raw_chain:
        return []

    safe_prefix: list[dict[str, Any]] = []
    for pid, name in raw_chain:
        key = normalize_app_name(str(name))
        if key in NEVER_EXCLUDE_SHELL_PROCESSES:
            break
        safe_prefix.append({"pid": int(pid), "name": str(name), "key": key})

    if not safe_prefix:
        return []

    agent_host_indices = [
        idx for idx, entry in enumerate(safe_prefix) if _is_antigravity_host_key(entry["key"])
    ]
    if agent_host_indices:
        end_idx = max(agent_host_indices)
        next_idx = end_idx + 1
        if next_idx < len(safe_prefix) and _is_terminal_host_key(safe_prefix[next_idx]["key"]):
            end_idx = next_idx
        selected = safe_prefix[: end_idx + 1]
    else:
        terminal_indices = [
            idx for idx, entry in enumerate(safe_prefix) if _is_terminal_host_key(entry["key"])
        ]
        if terminal_indices:
            selected = safe_prefix[: max(terminal_indices) + 1]
        else:
            selected = safe_prefix[:1]

    return [entry for entry in selected if entry["key"] not in NEVER_EXCLUDE_SHELL_PROCESSES]


def get_self_ancestor_pids(
    chain: Sequence[tuple[int, str]] | None = None,
) -> set[int]:
    """Return PIDs for the safe excluded ancestor entries."""
    return {entry["pid"] for entry in select_excluded_ancestor_entries(chain)}


def audit_exclusion_set(
    excluded_entries: Sequence[dict[str, Any]],
    always_exclude_processes: Sequence[str] = (),
) -> list[str]:
    """Audit excluded ancestor entries and configured process exclusions for anomalies."""
    warnings: list[str] = []

    for entry in excluded_entries:
        name = str(entry.get("name", ""))
        key = normalize_app_name(str(entry.get("key") or name))
        pid = entry.get("pid")
        label = name or key or f"pid={pid}"
        if key in NEVER_EXCLUDE_SHELL_PROCESSES:
            warnings.append(
                f"CRITICAL: OS/shell process '{label}' (pid={pid}, key='{key}') "
                "is in excluded_ancestor_entries; shell processes must never be excluded."
            )
        elif not _is_expected_host_key(key):
            warnings.append(
                f"WARNING: Unexpected non-host process '{label}' (pid={pid}, key='{key}') "
                "is in excluded_ancestor_entries."
            )

    for proc_name in always_exclude_processes:
        key = normalize_app_name(str(proc_name))
        if not key:
            continue
        if key in NEVER_EXCLUDE_SHELL_PROCESSES:
            warnings.append(
                f"CRITICAL: OS/shell process '{proc_name}' (key='{key}') "
                "is configured in always_exclude_processes; shell processes must never be excluded."
            )
        elif not _is_expected_host_key(key):
            warnings.append(
                f"WARNING: Unexpected non-host process '{proc_name}' (key='{key}') "
                "is configured in always_exclude_processes."
            )

    return warnings


def classify_app(
    process_name: str,
    *,
    always_exclude_processes: Sequence[str] = ("antigravity.exe", "agy.exe"),
    pid: int | None = None,
    self_ancestor_pids: set[int] | None = None,
) -> tuple[AppCategory, ApprovalTier, bool]:
    """Classify an application and return (category, max_allowed_tier, needs_extra_warning)."""
    if pid is not None and self_ancestor_pids is not None and pid in self_ancestor_pids:
        return ("always_excluded", "unapproved", True)

    app_key = normalize_app_name(process_name)
    excluded_keys = set(_HARDCODED_ALWAYS_EXCLUDED)
    for entry in always_exclude_processes:
        normalized = normalize_app_name(entry)
        if normalized:
            excluded_keys.add(normalized)

    if app_key in excluded_keys:
        return ("always_excluded", "unapproved", True)

    for app_set, category, max_tier, needs_warning in _CATEGORY_POLICY:
        if app_key in app_set:
            return (category, max_tier, needs_warning)

    return ("general", "full", False)


def required_tier_for_action(action: str) -> GrantedTier:
    """Return the minimum approval tier required to execute the named MCP action."""
    normalized = action.strip().lower()
    if normalized not in _ACTION_REQUIRED_TIERS:
        raise ValueError(f"Unknown action: {action!r}")
    return _ACTION_REQUIRED_TIERS[normalized]


def build_approval_prompt(
    app_name: str,
    tier: GrantedTier,
    category: AppCategory,
    needs_extra_warning: bool,
) -> ApprovalPrompt:
    """Build a human-readable, session-only confirmation prompt for an application."""
    app_key = normalize_app_name(app_name)
    display_name = app_name.strip() or app_key or "unknown"
    warning_text: str | None = None
    has_extra_warning = bool(needs_extra_warning or category in _CATEGORY_WARNINGS)
    if has_extra_warning:
        warning_text = _CATEGORY_WARNINGS.get(
            category,
            (
                f"HIGH-RISK WARNING ({category}): Granting {tier} access to "
                f"{display_name} carries elevated system risk."
            ),
        )

    lines = [
        f"Allow agy-computer-use to access '{display_name}'?",
        "",
        f"Application: {display_name} (key: {app_key})",
        f"Category: {category}",
        f"Requested Tier: {tier}",
        f"Permissions: {_TIER_DESCRIPTIONS[tier]}",
        "",
        "SESSION-ONLY NOTICE: This approval applies ONLY to the current session "
        "in memory and is never written to disk.",
    ]
    if warning_text is not None:
        lines.extend(["", warning_text])
    lines.extend(["", "Select Yes to approve for this session, or No to deny."])

    return ApprovalPrompt(
        app_key=app_key,
        app_name=display_name,
        requested_tier=tier,
        category=category,
        title=f"Computer Use Approval: {display_name} [{tier}]",
        message="\n".join(lines),
        has_extra_warning=has_extra_warning,
        warning_text=warning_text,
    )


def native_confirmation_dialog(prompt: ApprovalPrompt) -> bool:
    """Show a native Win32 Yes/No confirmation dialog; fail closed off interactive Default desktop."""
    if sys.platform != "win32":
        logger.warning(
            "Native confirmation dialog unavailable on non-Windows platform %s; failing closed.",
            sys.platform,
        )
        return False

    desktop = get_current_desktop_name()
    if desktop is None or desktop.lower() != "default":
        logger.warning(
            "Refusing to display native confirmation dialog on non-interactive desktop %r; failing closed.",
            desktop,
        )
        return False

    flags = _MB_YESNO | _MB_ICONWARNING | _MB_TOPMOST | _MB_SETFOREGROUND | _MB_DEFBUTTON2
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        message_box = user32.MessageBoxW
        message_box.argtypes = [
            wintypes.HWND,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.UINT,
        ]
        message_box.restype = ctypes.c_int
        result = message_box(0, prompt.message, prompt.title, flags)
        return result == _IDYES
    except (AttributeError, OSError):
        logger.exception("MessageBoxW failed while requesting user approval; failing closed.")
        return False


class ApprovalManager:
    """Thread-safe, session-only per-app approval store and policy enforcer."""

    def __init__(
        self,
        *,
        always_exclude_processes: Sequence[str] = ("antigravity.exe", "agy.exe"),
        dialog_fn: Callable[[ApprovalPrompt], bool] | None = None,
        self_ancestor_pids: set[int] | None = None,
        auto_prompt: bool = True,
        foreground_hwnd_fn: Callable[[], int] | None = None,
        max_prompts_per_minute: int = 6,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_prompts_per_minute <= 0:
            raise ValueError("max_prompts_per_minute must be > 0")
        self._lock = threading.RLock()
        self._prompt_lock = threading.RLock()
        self._approvals: dict[str, ApprovalRecord] = {}
        self._denied_apps: dict[str, str] = {}
        self._prompt_timestamps: deque[float] = deque()
        self._max_prompts_per_minute: int = int(max_prompts_per_minute)
        self._clock: Callable[[], float] = clock
        self._always_exclude_processes: tuple[str, ...] = tuple(always_exclude_processes)
        self._dialog_fn: Callable[[ApprovalPrompt], bool] = (
            native_confirmation_dialog if dialog_fn is None else dialog_fn
        )
        if self_ancestor_pids is None:
            entries = select_excluded_ancestor_entries()
            self._excluded_ancestor_entries: list[dict[str, Any]] = entries
            self._self_ancestor_pids: set[int] = {entry["pid"] for entry in entries}
        else:
            self._excluded_ancestor_entries = []
            self._self_ancestor_pids = set(self_ancestor_pids)
        self._auto_prompt = bool(auto_prompt)
        self._foreground_hwnd_fn = foreground_hwnd_fn

    @property
    def excluded_ancestor_entries(self) -> list[dict[str, Any]]:
        """Read-only copy of the selected excluded host ancestor entries."""
        return [dict(entry) for entry in self._excluded_ancestor_entries]

    @property
    def always_exclude_processes(self) -> tuple[str, ...]:
        """Read-only tuple of configured always-excluded process names."""
        return self._always_exclude_processes

    def _classify(
        self,
        process_name: str,
        *,
        pid: int | None = None,
    ) -> tuple[AppCategory, ApprovalTier, bool]:
        return classify_app(
            process_name,
            always_exclude_processes=self._always_exclude_processes,
            pid=pid,
            self_ancestor_pids=self._self_ancestor_pids,
        )

    def get_record(self, app_name: str) -> ApprovalRecord | None:
        """Return the active session ApprovalRecord for app_name, or None."""
        app_key = normalize_app_name(app_name)
        if not app_key:
            return None
        with self._lock:
            return self._approvals.get(app_key)

    def get_tier(self, app_name: str) -> ApprovalTier:
        """Return the currently granted tier for app_name, or 'unapproved'."""
        record = self.get_record(app_name)
        return "unapproved" if record is None else record.tier

    def is_window_always_excluded(self, win: WindowRect) -> bool:
        """Return True when win belongs to an always-excluded process or host ancestor PID."""
        category, _, _ = self._classify(win.process_name, pid=win.pid)
        return category == "always_excluded"

    def is_window_approved_for_view(self, win: WindowRect) -> bool:
        """Return True iff win is not always_excluded and has at least view_only approval."""
        if self.is_window_always_excluded(win):
            return False
        return self.get_tier(win.process_name) != "unapproved"

    def list_apps(self, windows: Sequence[WindowRect]) -> list[dict[str, Any]]:
        """Summarize visible windows grouped by normalized app with untrusted titles tagged."""
        grouped: dict[str, list[WindowRect]] = {}
        for win in windows:
            app_key = normalize_app_name(win.process_name)
            grouped.setdefault(app_key, []).append(win)

        with self._lock:
            denied_keys = set(self._denied_apps)

        entries: list[dict[str, Any]] = []
        for app_key, app_windows in grouped.items():
            display_name = next(
                (w.process_name for w in app_windows if w.process_name.strip()),
                app_key,
            )
            any_excluded = any(self.is_window_always_excluded(w) for w in app_windows)
            all_excluded = all(self.is_window_always_excluded(w) for w in app_windows)
            category, max_tier, needs_warning = self._classify(display_name)
            if all_excluded:
                category = "always_excluded"
                max_tier = "unapproved"
                needs_warning = True

            current_tier: ApprovalTier = (
                "unapproved" if all_excluded else self.get_tier(display_name)
            )

            seen_pids: list[int] = []
            for win in app_windows:
                if win.pid not in seen_pids:
                    seen_pids.append(win.pid)

            entries.append(
                {
                    "app_name": display_name,
                    "app_key": app_key,
                    "category": category,
                    "current_tier": current_tier,
                    "max_allowed_tier": max_tier,
                    "always_excluded": any_excluded,
                    "session_denied": app_key in denied_keys,
                    "needs_extra_warning": needs_warning,
                    "window_count": len(app_windows),
                    "pids": seen_pids,
                    "untrusted_window_titles": {
                        "data_classification": DATA_CLASSIFICATION_UNTRUSTED,
                        "titles": [win.title for win in app_windows],
                    },
                }
            )
        return entries

    def request_app_access(
        self,
        app_name: str,
        tier: GrantedTier,
        *,
        pid: int | None = None,
    ) -> ApprovalDecision:
        """Request session-only access for app_name at tier, prompting via dialog_fn if needed."""
        if tier not in _GRANTED_TIERS:
            raise ValueError(f"Invalid requested tier: {tier!r}")

        app_key = normalize_app_name(app_name)
        if not app_key:
            return ApprovalDecision(
                allowed=False,
                status="denied",
                app_key="",
                app_name=app_name,
                current_tier="unapproved",
                required_tier=tier,
                category="general",
                reason="Cannot approve an empty application name.",
                record=None,
                prompted=False,
            )

        category, max_tier, needs_warning = self._classify(app_name, pid=pid)
        if category == "always_excluded":
            return ApprovalDecision(
                allowed=False,
                status="always_excluded",
                app_key=app_key,
                app_name=app_name,
                current_tier="unapproved",
                required_tier=tier,
                category="always_excluded",
                reason=f"Application '{app_name}' is always excluded from automation.",
                record=None,
                prompted=False,
            )

        with self._prompt_lock:
            existing = self.get_record(app_name)
            current_tier: ApprovalTier = "unapproved" if existing is None else existing.tier

            if TIER_RANK[tier] > TIER_RANK[max_tier]:
                return ApprovalDecision(
                    allowed=False,
                    status="policy_blocked",
                    app_key=app_key,
                    app_name=app_name,
                    current_tier=current_tier,
                    required_tier=tier,
                    category=category,
                    reason=(
                        f"Requested tier '{tier}' exceeds policy maximum '{max_tier}' "
                        f"for category '{category}'."
                    ),
                    record=existing,
                    prompted=False,
                )

            if existing is not None and TIER_RANK[existing.tier] >= TIER_RANK[tier]:
                return ApprovalDecision(
                    allowed=True,
                    status="approved",
                    app_key=app_key,
                    app_name=existing.app_name,
                    current_tier=existing.tier,
                    required_tier=tier,
                    category=category,
                    reason=f"Application '{existing.app_name}' is already approved at '{existing.tier}'.",
                    record=existing,
                    prompted=False,
                )

            with self._lock:
                already_denied = app_key in self._denied_apps
            if already_denied:
                return ApprovalDecision(
                    allowed=False,
                    status="denied",
                    app_key=app_key,
                    app_name=app_name,
                    current_tier=current_tier,
                    required_tier=tier,
                    category=category,
                    reason=(
                        f"Application '{app_name}' was already denied in this session; "
                        "re-prompting is refused until the server is restarted."
                    ),
                    record=existing,
                    prompted=False,
                )

            now = float(self._clock())
            cutoff = now - 60.0
            with self._lock:
                while self._prompt_timestamps and self._prompt_timestamps[0] <= cutoff:
                    self._prompt_timestamps.popleft()
                if len(self._prompt_timestamps) >= self._max_prompts_per_minute:
                    return ApprovalDecision(
                        allowed=False,
                        status="prompt_throttled",
                        app_key=app_key,
                        app_name=app_name,
                        current_tier=current_tier,
                        required_tier=tier,
                        category=category,
                        reason=(
                            f"Approval prompt limit reached ({self._max_prompts_per_minute} dialogs per minute). "
                            "Try again later."
                        ),
                        record=existing,
                        prompted=False,
                    )
                self._prompt_timestamps.append(now)

            prompt = build_approval_prompt(app_name, tier, category, needs_warning)
            try:
                approved = bool(self._dialog_fn(prompt))
            except Exception:
                logger.exception(
                    "Approval dialog callback raised for %s (%s); failing closed.",
                    app_key,
                    tier,
                )
                approved = False

            if not approved:
                with self._lock:
                    self._denied_apps[app_key] = datetime.now(timezone.utc).isoformat()
                return ApprovalDecision(
                    allowed=False,
                    status="denied",
                    app_key=app_key,
                    app_name=app_name,
                    current_tier=current_tier,
                    required_tier=tier,
                    category=category,
                    reason=f"User denied '{tier}' access for '{app_name}'.",
                    record=existing,
                    prompted=True,
                )

            record = ApprovalRecord(
                app_key=app_key,
                app_name=prompt.app_name,
                tier=tier,
                category=category,
                approved_at=datetime.now(timezone.utc).isoformat(),
                approved_via="native_dialog",
            )
            with self._lock:
                self._approvals[app_key] = record

            return ApprovalDecision(
                allowed=True,
                status="approved",
                app_key=app_key,
                app_name=record.app_name,
                current_tier=record.tier,
                required_tier=tier,
                category=category,
                reason=f"User approved '{record.app_name}' at tier '{tier}' for this session.",
                record=record,
                prompted=True,
            )

    def check_or_prompt_action(
        self,
        app_name: str,
        action: str,
        *,
        pid: int | None = None,
        auto_prompt: bool | None = None,
    ) -> ApprovalDecision:
        """Enforce exclusion and category tier caps, prompting once if auto_prompt is enabled."""
        required_tier = required_tier_for_action(action)
        app_key = normalize_app_name(app_name)
        category, max_tier, _ = self._classify(app_name, pid=pid)

        if category == "always_excluded":
            return ApprovalDecision(
                allowed=False,
                status="always_excluded",
                app_key=app_key,
                app_name=app_name,
                current_tier="unapproved",
                required_tier=required_tier,
                category="always_excluded",
                reason=f"Application '{app_name}' is always excluded from automation.",
                record=None,
                prompted=False,
            )

        existing = self.get_record(app_name)
        current_tier: ApprovalTier = "unapproved" if existing is None else existing.tier

        if TIER_RANK[required_tier] > TIER_RANK[max_tier]:
            return ApprovalDecision(
                allowed=False,
                status="policy_blocked",
                app_key=app_key,
                app_name=app_name,
                current_tier=current_tier,
                required_tier=required_tier,
                category=category,
                reason=(
                    f"Action '{action}' requires tier '{required_tier}', which exceeds "
                    f"policy maximum '{max_tier}' for category '{category}'."
                ),
                record=existing,
                prompted=False,
            )

        if existing is not None and TIER_RANK[existing.tier] >= TIER_RANK[required_tier]:
            return ApprovalDecision(
                allowed=True,
                status="approved",
                app_key=app_key,
                app_name=existing.app_name,
                current_tier=existing.tier,
                required_tier=required_tier,
                category=category,
                reason=f"Session approval '{existing.tier}' permits action '{action}'.",
                record=existing,
                prompted=False,
            )

        should_prompt = self._auto_prompt if auto_prompt is None else bool(auto_prompt)
        if not should_prompt:
            return ApprovalDecision(
                allowed=False,
                status="tier_insufficient",
                app_key=app_key,
                app_name=app_name,
                current_tier=current_tier,
                required_tier=required_tier,
                category=category,
                reason=(
                    f"Action '{action}' requires tier '{required_tier}' "
                    f"(current: '{current_tier}')."
                ),
                record=existing,
                prompted=False,
            )

        return self.request_app_access(app_name, required_tier, pid=pid)

    def resolve_window_at_screen_point(
        self,
        sx: int,
        sy: int,
        windows: Sequence[WindowRect],
    ) -> WindowRect | None:
        """Return the topmost visible window containing screen point (sx, sy), or None."""
        for win in sorted(windows, key=lambda w: w.z_order):
            if win.right <= win.left or win.bottom <= win.top:
                continue
            if win.left <= sx < win.right and win.top <= sy < win.bottom:
                return win
        return None

    def resolve_foreground_window(
        self,
        windows: Sequence[WindowRect],
    ) -> WindowRect | None:
        """Return the WindowRect matching the current foreground HWND, or None if unmatched."""
        hwnd = 0
        if self._foreground_hwnd_fn is not None:
            try:
                hwnd = int(self._foreground_hwnd_fn())
            except Exception:
                hwnd = 0
        elif sys.platform == "win32" and win32gui is not None:
            try:
                hwnd = int(win32gui.GetForegroundWindow())
            except Exception:
                hwnd = 0

        if hwnd <= 0:
            return None
        for win in windows:
            if win.hwnd == hwnd:
                return win
        return None

    def revoke_all(self) -> None:
        """Clear all in-memory session approvals, session denials, and prompt throttle history."""
        with self._lock:
            self._approvals.clear()
            self._denied_apps.clear()
            self._prompt_timestamps.clear()


class WindowIsolator:
    """Computes excluded capture HWNDs and optionally hides/restores unapproved windows."""

    def __init__(
        self,
        approval_manager: ApprovalManager,
        *,
        mode: Literal["mask", "hide", "off"] = "mask",
        show_window_fn: Callable[[int, int], bool] | None = None,
    ) -> None:
        if mode not in ("mask", "hide", "off"):
            raise ValueError(f"Unsupported isolation mode: {mode!r}")
        self._approval_manager = approval_manager
        self._mode: Literal["mask", "hide", "off"] = mode
        self._show_window_fn = show_window_fn
        self._lock = threading.RLock()
        self._hidden_hwnds: list[int] = []
        self._command_hidden_hwnds: set[int] = set()

    @property
    def mode(self) -> Literal["mask", "hide", "off"]:
        """Configured window isolation mode."""
        return self._mode

    @property
    def hidden_hwnds(self) -> tuple[int, ...]:
        """Snapshot of currently tracked hidden window HWNDs."""
        with self._lock:
            return tuple(self._hidden_hwnds)

    def _resolve_show_window_fn(self) -> Callable[[int, int], Any] | None:
        if self._show_window_fn is not None:
            return self._show_window_fn
        if sys.platform == "win32" and win32gui is not None:
            return win32gui.ShowWindow
        return None

    def excluded_hwnds_for_capture(self, windows: Sequence[WindowRect]) -> set[int]:
        """Return HWNDs to mask out of screenshots, always excluding host/agy windows."""
        excluded: set[int] = set()
        for win in windows:
            if self._approval_manager.is_window_always_excluded(win):
                excluded.add(win.hwnd)
            elif self._mode != "off" and not self._approval_manager.is_window_approved_for_view(win):
                excluded.add(win.hwnd)
        return excluded

    def isolate_unapproved_windows(
        self,
        windows: Sequence[WindowRect],
        *,
        send_window_commands: bool = False,
    ) -> list[int]:
        """In hide mode with send_window_commands=True, hide unapproved non-excluded windows."""
        if self._mode != "hide" or not send_window_commands:
            return []

        show_fn = self._resolve_show_window_fn()
        if show_fn is None:
            return []

        hidden_now: list[int] = []
        for win in windows:
            if self._approval_manager.is_window_always_excluded(win):
                continue
            if self._approval_manager.is_window_approved_for_view(win):
                continue

            with self._lock:
                if win.hwnd in self._hidden_hwnds:
                    continue

            try:
                show_fn(win.hwnd, _SW_HIDE)
            except Exception:
                logger.exception("ShowWindow(SW_HIDE) failed for hwnd=%s", win.hwnd)
                continue

            with self._lock:
                if win.hwnd not in self._hidden_hwnds:
                    self._hidden_hwnds.append(win.hwnd)
                self._command_hidden_hwnds.add(win.hwnd)
            hidden_now.append(win.hwnd)

        return hidden_now

    def restore_hidden_windows(
        self,
        *,
        send_window_commands: bool | None = None,
    ) -> list[int]:
        """Restore tracked hidden windows via SW_SHOWNOACTIVATE and clear tracking state."""
        with self._lock:
            hwnds = list(self._hidden_hwnds)
            command_hwnds = set(self._command_hidden_hwnds)
            self._hidden_hwnds.clear()
            self._command_hidden_hwnds.clear()

        if not hwnds:
            return []

        if send_window_commands is False:
            logger.info(
                "Dry-run restore_hidden_windows cleared %d tracked hwnd(s) without ShowWindow.",
                len(hwnds),
            )
            return []

        if send_window_commands is None:
            target_hwnds = [h for h in hwnds if h in command_hwnds]
            if not target_hwnds:
                return []
        else:
            target_hwnds = hwnds

        show_fn = self._resolve_show_window_fn()
        if show_fn is None:
            return []

        restored: list[int] = []
        for hwnd in target_hwnds:
            try:
                show_fn(hwnd, _SW_SHOWNOACTIVATE)
                restored.append(hwnd)
            except Exception:
                logger.exception("ShowWindow(SW_SHOWNOACTIVATE) failed for hwnd=%s", hwnd)
        return restored
