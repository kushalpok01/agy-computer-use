# agy-computer-use

A safety-hardened local **stdio MCP server** bringing Claude-style desktop Computer Use (`screenshot -> act -> re-capture -> verify`) to **Google Antigravity (`agy`)**.

Now powered by a standalone **Native C++20 binary** (`bin/agy-computer-use.exe`, zero Python runtime required) built and verified on **Windows 11** (`125%` DPI scaling, `normalized_1000` coordinate grid), with a Python reference fallback.

---

## Native C++20 Performance

| Operation | Native C++20 (`bin/agy-computer-use.exe`) |
| :--- | :--- |
| Cold start (`spawn` + `initialize` + `list_tools`, 17 tools) | **~51–58 ms** |
| `list_apps` (Win32 Z-order enumeration + classification) | **~2.6–2.9 ms** |
| `draw_strokes` (3 strokes, ~394 interpolated spline pts, 2 `pre_clicks`, dry-run) | **<5 ms** round-trip |

Rebuild the standalone binary at any time with:
```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_native.ps1
```

---

## Key Safety Controls

- **Safe input gating:** Enforces `allow_unapproved = false` so native per-app confirmation dialogs protect every app even in live mode, and supports `--dry-run` (default when configuring via `scripts/setup_device.py` without `--live`).
- **Per-app session-only approvals:** Every target app starts `unapproved` and requires explicit user consent via a native Win32 Yes/No dialog (`MB_DEFBUTTON2`, defaulting to **No**). Approvals live only in memory for the current session; denying an app blocks re-prompting for the rest of the session (`session_denied`), and prompts are throttled (`6`/min).
- **Category tier caps:**
  - `general` (e.g., Notepad, Calculator, Paint) & `browser` (with high-risk warning): up to `full`
  - `terminal` & `ide`: hard-capped at `click_only` (no typing)
  - `finance`: hard-capped at `view_only`
  - `always_excluded` (`Antigravity.exe`, `agy.exe`, and host ancestor chain stopping before `explorer.exe`): never visible or actionable
- **Z-order window isolation:** Unapproved and excluded windows are blacked out (`#141414`) in screenshots before the model ever sees them (click-through transparent overlays such as cursor HUDs are ignored so they never blank out or hijack clicks on real apps underneath).
- **Global kill switch (`<5 ms`):** Pressing **`Ctrl+Shift+Q`** (configurable via `safety.killswitch_key` in `agy_computer_use/config.toml`) trips an in-memory `AbortState`, immediately releases held mouse buttons/modifiers, and causes all subsequent tool calls to return `aborted_by_user` until the server is restarted (no reset tool is exposed to the model).
- **Single-session lock:** Exclusive PID/heartbeat lock prevents two server instances from contending for the desktop.
- **Prompt-injection hygiene:** Every screenshot and window title list is tagged `data_classification: "untrusted_screen_content"`, reinforced by `rules/computer-use-rules.md`.
- **Redacting JSONL audit log:** Every tool call is logged to `logs/audit.jsonl` with base64 images stripped and password fields/secret tokens automatically redacted (`[REDACTED: len=...]`).

---

## MCP Tools (17)

| Tool | Purpose |
| :--- | :--- |
| `screenshot` *(eager)* | Capture an isolated desktop screenshot (`0-1000` normalized coordinates, origin top-left). |
| `batch` *(eager)* | Execute a sequential list of GUI actions in one round-trip, short-circuiting on error/abort and returning one screenshot. |
| `draw_strokes` *(eager)* | High-speed multi-stroke drawing (up to 500 strokes/call) with Catmull-Rom smooth splines (`smooth: true`), crisp polylines (`smooth: false`), closed loops (`closed: true`), mid-call `pre_clicks` for palette/brush switching, and single-point `[[x, y]]` bucket fills. |
| `launch_app` *(eager)* | Launch a desktop app or open an `http`/`https` URL directly on the interactive desktop (or restore/focus an already-open/minimized window) with one-step native confirmation and foreground focus. |
| `zoom` *(eager)* | High-resolution (`1.0` scale) crop of `(x1, y1, x2, y2)` for reading small text/UI. |
| `list_apps` *(eager)* | List visible and minimized desktop apps, their approval tier, category cap, and `session_denied` state. |
| `request_app_access` *(eager)* | Request session-only `view_only`, `click_only`, or `full` access via native dialog (automatically restores minimized windows to the foreground). |
| `click` / `double_click` / `right_click` *(eager)* | Mouse clicks at `(x, y)` (supports `include_screenshot=false` for chaining). |
| `mouse_move` / `drag` / `scroll` *(eager)* | Pointer movement, interpolated drag `(x1, y1) -> (x2, y2)`, and scroll wheel. |
| `type_text` *(eager)* | Chunked UTF-16LE Unicode text input into the focused approved window. |
| `key` *(eager)* | Keyboard key or shortcut combo (e.g., `ctrl+a`, `ctrl+c`, `enter`). |
| `wait` *(eager)* | Abort-aware pause (capped at 10s) followed by a fresh screenshot. |
| `cursor_position` *(eager)* | Return current cursor coordinates in model space plus a fresh screenshot. |

---

## Clone & Setup on Any Device (Windows 11)

### 1. Clone (Prebuilt Binary Included, or Rebuild from Source)
```powershell
git clone https://github.com/kushalpok01/agy-computer-use.git
cd agy-computer-use

# Optional: rebuild bin\agy-computer-use.exe from source (requires MSVC + CMake + Ninja)
powershell -ExecutionPolicy Bypass -File scripts\build_native.ps1
```
*(A prebuilt standalone `bin\agy-computer-use.exe` is already included, so no `.venv` or compiler is required to run it. Running `build_native.ps1` rebuilds the binary and runs `native\build\test_native.exe`. To run the Python test suite or `--use-python` fallback, install `.venv` with `uv venv .venv --python 3.13` and `uv pip install --python .venv\Scripts\python.exe -e ".[dev]"`.)*

### 2. Configure for This Device (One Command)
Run `scripts/setup_device.py` to auto-configure paths for the folder you cloned into. It automatically prefers `bin\agy-computer-use.exe` when present (pass `--use-python` to opt back into `.venv\Scripts\python.exe`):

- **Option A — Global Antigravity Plugin (recommended — works in *any* workspace with a 1-click toggle in Customizations > Plugins):**
  ```powershell
  # Live mode (per-app native approval popups still enforced):
  python scripts\setup_device.py --plugin --live
  ```
  *(Omit `--live` for safe dry-run mode. Installing as a plugin automatically removes the workspace `.agents/mcp_config.json` so two instances never race on the session lock.)*

- **Option B — Workspace-Only (only active when `agy-computer-use` is your open workspace):**
  ```powershell
  # Safe dry-run (default):
  python scripts\setup_device.py

  # Or live mode:
  python scripts\setup_device.py --live
  ```

### 3. Reload & Verify
Reload the Antigravity window, then optionally run the test suite:
```powershell
.venv\Scripts\python.exe -m pytest -v tests
```
Verify `dry_run` and `exclusion_warnings=[]` in `logs/server_startup.log`.

---

## Documentation

- [docs/AGY_SETUP.md](docs/AGY_SETUP.md) — Full setup, configuration reference, discovery, and recovery guide
- [docs/ASSUMPTIONS.md](docs/ASSUMPTIONS.md) — Verified platform, DPI, UIPI, and coordinate findings
- [docs/E2E_REPORT.md](docs/E2E_REPORT.md) — Live Phase 5 end-to-end test results & audit findings
- [rules/computer-use-rules.md](rules/computer-use-rules.md) — Always-on safety rules for Antigravity
