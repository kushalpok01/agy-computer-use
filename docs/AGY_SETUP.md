# Antigravity (`agy`) Setup Guide for `agy-computer-use` (Windows 11)

This guide covers reproducible installation, configuration, workspace MCP/rules registration, discovery verification, dry-run-to-live switching, kill-switch recovery, audit inspection, and known platform boundaries on Windows 11.

---

## 1. Reproducible Windows 11 Setup from Scratch

### Native C++20 Binary (Recommended — Zero Python Runtime)

1. **Build the standalone native binary**:
   ```powershell
   powershell -ExecutionPolicy Bypass -File d:\t\scripts\build_native.ps1
   ```
   This builds `d:\t\bin\agy-computer-use.exe` (CMake + Ninja Release) and runs the native C++ unit test suite (`d:\t\native\build\test_native.exe`).

2. **Measured Native Latency**:
   - Cold start (`spawn` + `initialize` + `list_tools` returning all **16** tools including `draw_strokes`): **~53–58 ms**
   - `list_apps`: **~2.6–2.9 ms**
   - `draw_strokes` (3 strokes, ~394 interpolated Catmull-Rom/polyline points, 2 `pre_clicks`, dry-run): **<5 ms** round-trip
   - Live `BitBlt` `screenshot` / `zoom` capture benchmarks run on the interactive `Default` desktop (e.g., via `d:\t\.venv\Scripts\python.exe -m pytest -v -s d:\t\tests\test_native_mcp_e2e.py` from a normal Windows terminal).

### Optional Python Virtual Environment (Tests & `--use-python` Fallback)

1. **Prerequisites**:
   - Windows 11 with Python `>= 3.11` (verified on Python `3.13.9`)
   - [`uv`](https://docs.astral.sh/uv/) installed on `PATH`

2. **Create the project-local virtual environment and editable install**:
   ```powershell
   uv venv d:\t\.venv --python 3.13
   uv pip install --python d:\t\.venv\Scripts\python.exe -e "d:\t[dev]"
   ```
   *(Fallback if `--python 3.13` is unavailable on your machine: `uv venv d:\t\.venv`.)*

3. **Verify native & Python test suites**:
   ```powershell
   d:\t\native\build\test_native.exe
   d:\t\.venv\Scripts\python.exe -m pytest -v d:\t\tests\test_setup_device.py d:\t\tests\test_native_mcp_e2e.py
   ```

---

## 2. Configuration Reference (`agy_computer_use/config.toml`)

`agy_computer_use.config.load_config(path=None)` checks:
1. Explicit `path` argument (e.g., `--config <path>`)
2. `AGY_CU_CONFIG` environment variable
3. Package default `agy_computer_use/config.toml`

### `[capture]`

| Field | Default | Purpose |
|---|---|---|
| `max_long_edge` | `1280` | Maximum pixel dimension of the screenshot/zoom long edge sent to the model. |
| `coordinate_mode` | `"normalized_1000"` | Coordinate space exposed to tools (`"normalized_1000"` for Gemini 0–1000 grid, or `"pixels"`). |
| `image_format` | `"JPEG"` | Encoded image format (`"JPEG"` for fast inline vision transfer, `"PNG"`, or `"WEBP"`). |
| `jpeg_quality` | `80` | JPEG quality (`1..100`) when `image_format = "JPEG"`. |
| `monitor_index` | `0` | `mss` monitor index (`0` = full virtual desktop across all monitors, `1..N` = individual monitor). |
| `always_exclude_processes` | `["antigravity.exe", "agy.exe"]` | Processes always excluded from screenshots and automation. Host terminal/IDE ancestors are detected dynamically up to (and stopping strictly before) Windows shell/OS processes such as `explorer.exe`, `services.exe`, `winlogon.exe`, and `dwm.exe`. |

### `[safety]`

| Field | Default | Purpose |
|---|---|---|
| `killswitch_key` | `"ctrl+shift+q"` | Primary global hotkey that trips the emergency abort latch and releases held inputs (changed from `"esc"` to prevent accidental trips in desktop apps). |
| `killswitch_secondary_combo` | `"ctrl+shift+q"` | Secondary global hotkey combo that also trips the emergency abort latch. |
| `max_actions_per_minute` | `30` | Sliding 60-second rate limit across acting tools. |
| `max_approval_prompts_per_minute` | `6` | Sliding 60-second limit on native confirmation dialogs to prevent prompt flooding. |
| `max_actions_without_change` | `5` | Consecutive acting calls with an identical screenshot SHA-256 before refusing (`stalled_no_screen_change`). |
| `window_isolation_mode` | `"mask"` | `"mask"` (Z-order pixel masking of unapproved/excluded windows), `"hide"` (hides unapproved windows and restores on abort/exit), or `"off"` (still masks always-excluded windows). |
| `lock_file` | `""` | Path for the single-instance session lock; empty string defaults to `<tempdir>/agy-computer-use.lock`. |
| `lock_heartbeat_seconds` | `3.0` | Heartbeat refresh interval while a session holds the lock. |
| `lock_stale_seconds` | `15.0` | Age after which a dead-PID or expired-heartbeat lock file is treated as stale and recovered. |
| `auto_prompt_on_first_action` | `true` | Automatically triggers a native Win32 confirmation dialog when an acting tool targets an unapproved non-excluded app. |
| `abort_reset_token_file` | `""` | Optional out-of-band token file used by host operators to reset an active `AbortState` (the model has no reset tool). |
| `audit_log_path` | `"logs/audit.jsonl"` | Path to the structured JSONL audit log (relative to `cwd` if not absolute). |
| `startup_log_path` | `"logs/server_startup.log"` | Path to the startup diagnostic snapshot written on every server launch. |

### `[input]`

| Field | Default | Purpose |
|---|---|---|
| `driver` | `"auto"` | Input driver backend (`"auto"`, `"win32"`, etc.). |
| `dry_run` | `true` | Safe default: validates, resolves target coordinates, and logs planned actions without sending live OS input. |
| `allow_unapproved` | `false` | Must stay `false` in normal operation; setting `true` bypasses Phase 3 per-app approval requirements in the driver and emits a loud `WARNING` on startup. |
| `move_duration` | `0.0` | Pointer move duration in seconds. |
| `drag_duration` | `0.25` | Default drag duration in seconds when `steps` interpolate between start and end. |
| `drag_steps` | `20` | Default interpolation steps for `drag`. |
| `type_chunk_size` | `8` | Characters per UTF-16LE `SendInput` batch in `type_text`. |
| `type_chunk_delay` | `0.015` | Delay in seconds between typing chunks (abortable via kill switch). |
| `post_action_delay` | `0.15` | Settling delay in seconds after a live action before capturing the verification screenshot. |

---

## 3. Workspace MCP & Rules Registration

### Why Workspace Registration (`.agents/`) Instead of Global (`~/.gemini/`)

Per Antigravity docs (`https://antigravity.google/docs/mcp.md` and `https://antigravity.google/docs/rules.md`), workspace-scoped configuration lives in `<workspace>/.agents/mcp_config.json` and `<workspace>/.agents/rules/*.md`. Keeping registration inside `d:\t\.agents\` keeps the server scoped to this workspace and leaves your global `~/.gemini/` configuration untouched.

### MCP Registration (`mcp_config.json`)

Use `scripts/setup_device.py` to generate either a workspace config (`.agents/mcp_config.json`) or a global plugin (`~/.gemini/config/plugins/agy-computer-use/`). By default it prefers the standalone native binary `bin\agy-computer-use.exe` (args `[]` for `--live`, `["--dry-run"]` for dry-run) with zero `.venv` requirement; pass `--use-python` to opt back into `.venv\Scripts\python.exe -m agy_computer_use.server`.

**Tool loading configuration**:
- All **17** tools (`screenshot`, `batch`, `draw_strokes`, `launch_app`, `click`, `double_click`, `right_click`, `mouse_move`, `drag`, `scroll`, `type_text`, `key`, `wait`, `cursor_position`, `zoom`, `list_apps`, `request_app_access`) are registered with `{"eager": true}` and deliberately do **NOT** set `"background": "always"`. Per `https://antigravity.google/docs/mcp.md`, `"background": "always"` forces tools to run asynchronously as background tasks, which would break sequential GUI observe-act-verify loops.

### Rules Placement & Frontmatter (`trigger: always_on`)

Identical rule files are stored at:
- `d:\t\rules\computer-use-rules.md` (canonical workspace reference)
- `d:\t\.agents\rules\computer-use-rules.md` (Antigravity workspace discovery path)

Per `https://antigravity.google/docs/rules.md`, files under `rules/*.md` **must** begin with YAML frontmatter containing a valid `trigger` (`always_on`, `model_decision`, `glob`, or `manual`) and `description`, or Antigravity silently discards them. `trigger: always_on` is used so that tool-fallback priority, `0-1000` top-left coordinate rules, untrusted-screen-content framing, secret-typing prohibition, and abort/denial stop rules are always active before any GUI tool is selected.

---

## 4. Verifying Discovery in Antigravity

- **`agy` CLI (TUI)**: Run `agy` from a normal Windows terminal inside `d:\t` and enter `/mcp` to open the Interactive MCP Manager Overlay. *(Note: `https://antigravity.google/docs/cli/reference.md` does not document a standalone non-interactive `agy mcp list` subcommand.)*
- **Antigravity App**: Open **Customizations > Installed > MCP Servers**.
- **Antigravity IDE**: Open **... > MCP Servers**.
- **Startup Diagnostics**: Inspect `d:\t\logs\server_startup.log` after the server starts to confirm:
  - `desktop_name == "Default"` and `is_interactive_default_desktop == true`
  - `awareness_enabled == true`
  - `exclusion_warnings == []` (confirming `explorer.exe` and system shell processes are not excluded)
  - `lock_status == "acquired"`

---

## 5. Switching Deliberately from Dry-Run to Live Input

1. Edit `d:\t\agy_computer_use\config.toml`:
   - Set `[input] dry_run = false`
   - Keep `[input] allow_unapproved = false` so Phase 3 per-app native Win32 confirmation dialogs remain enforced. *(Only set `allow_unapproved = true` for controlled local test harnesses; doing so logs a loud `WARNING` at startup.)*
2. Edit `d:\t\.agents\mcp_config.json`:
   - Add `"disabled": true` to `agy-computer-use`
   - Remove `"disabled": true` (or set `"disabled": false`) on `agy-computer-use-live`
3. Restart `agy` / reload MCP servers so the live process starts on your interactive `Default` desktop.
4. During live operation:
   - Unapproved non-excluded apps are masked out of screenshots until approved (`view_only`, `click_only`, or `full`) via native Yes/No dialog (`request_app_access` or first-action auto-prompt).
   - High-risk categories (`terminal`, `ide`, `file_manager`, `system_settings`) display extra warnings and tier caps (`browser`/`finance` capped at `view_only`; `terminal`/`ide` capped at `click_only`).
   - Denying an app blocks re-prompting for the remainder of the session, and prompt dialogs are throttled to `max_approval_prompts_per_minute` (`6`/min).

---

## 6. Recovering After a Kill-Switch Abort

Pressing `Ctrl+Shift+Q` (or the configured `safety.killswitch_key`) immediately trips `AbortState`, releases held Win32 modifier keys and mouse buttons, restores any windows hidden in `"hide"` mode, releases the single-instance session lock, and causes every tool to return `aborted_by_user`.

The MCP server exposes **no reset tool** to the model. To re-enable computer use after an abort:
- **Recommended**: Restart the `agy-computer-use` MCP server process (which also clears in-memory session approvals), **or**
- **Out-of-band operator reset**: Configure `safety.abort_reset_token_file` and call `AbortState.reset(confirmation_token=...)` / `AbortState.reset(authorized=True)` from a trusted host-side harness outside the model's tool surface.

---

## 7. Inspecting `logs/audit.jsonl` & Password Redaction

Every tool call (including `screenshot`, `list_apps`, `request_app_access`, validation failures, refusals, and aborts) appends one JSON line to `d:\t\logs\audit.jsonl`:
- Base64 image payloads are stripped (`[BASE64_IMAGE_STRIPPED: len=...]`).
- Before logging `type_text` (or single printable `key` events), `AuditLogger` inspects the focused Win32 control (`ES_PASSWORD` style, `EM_GETPASSWORDCHAR`, window title/process keywords such as `password`/`login`/`1password`/`bitwarden`/`keepass`) and secret token prefixes (`ghp_`, `github_pat_`, `sk-`, `AKIA`, `AIza`, private keys). Matching inputs are replaced with `[REDACTED: len=...]` before hitting disk.

---

## 8. Known Limitations

- **Windows UIPI**: A non-elevated `agy-computer-use` server cannot inject input into elevated (Administrator) windows; actions targeting elevated windows fail closed with `"Target window is elevated; this server is not. Input was not delivered."`
- **`SetWindowDisplayAffinity` Cross-Process Restriction**: `WDA_EXCLUDEFROMCAPTURE` only works on windows owned by the calling process (`ERROR_ACCESS_DENIED` cross-process), so window isolation uses Z-order-aware pixel masking in `capture.py` (or optional `"hide"` mode).
- **Non-Interactive Sandbox Desktops (`exebox-...`)**: Processes spawned inside sandboxed `run_command` environments run on a non-interactive desktop where `BitBlt` fails (`WinError 5`) and `native_confirmation_dialog` fails closed (`False`). Run live sessions from a normal Windows desktop terminal or Antigravity App/IDE.
- **macOS & Linux Live Hardware**: macOS Retina (`dpi_scale=2.0`) and Linux X11 multi-monitor paths are covered by unit tests with simulated geometries in `tests/test_coords.py` and `tests/test_capture.py`, but have **not** been live-tested on macOS or Linux hardware.
