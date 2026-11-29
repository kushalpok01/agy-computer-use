# Environment Assumptions & Verified Platform Findings

This document records verified host, platform, MCP, and model-coordinate findings for `agy-computer-use`.

## 1. Host OS & Display Geometry

- **Host OS**: Windows 11 (`Win32NT 10.0.26300.0`)
- **Python**: `3.13.9`
- **Primary monitor**: `\\.\DISPLAY1`
  - **Physical resolution**: `1920x1080`
  - **DPI-unaware logical resolution**: `1536x864`
  - **OS DPI scaling**: `1.25x` (`125%`)
- **DPI awareness alignment**:
  - Enabling `SetProcessDpiAwarenessContext(PER_MONITOR_AWARE_V2)` (with fallback `SetProcessDpiAwareness(2)`) aligns `mss`, `GetSystemMetrics`, `DwmGetWindowAttribute`, `GetWindowRect`, `SetCursorPos`, `GetCursorPos`, `WindowFromPoint`, and `SendInput` (`MOUSEEVENTF_VIRTUALDESK | MOUSEEVENTF_ABSOLUTE`) in unified physical virtual-screen coordinates.
  - Under this alignment on Windows, `dpi_scale = 1.0` relative to capture pixels, while `display_dpi_scale = 1.25` records the OS UI scale factor.

## 2. Windows Window Isolation & UIPI Caveats

- **Window exclusion from capture**:
  - `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)` only works on windows owned by the calling process; cross-process calls return `ERROR_ACCESS_DENIED`.
  - Consequently, window isolation on Windows uses Z-order-aware pixel masking in `capture.py` (with optional hide/restore support in Phase 3).
- **UIPI (User Interface Privilege Isolation)**:
  - Under Windows UIPI, a non-elevated MCP server process cannot inject synthetic input into elevated/Administrator windows.
- **Sandboxed execution desktop boundary**:
  - Antigravity's sandboxed `run_command` executes on a non-interactive Windows desktop (`exebox-...`), where cross-desktop live screen `BitBlt` (`mss` / `PIL.ImageGrab`) is denied (`WinError 5` / Access is denied).
  - By contrast, the MCP server launched by `agy` or a user's normal terminal runs on the interactive `Default` desktop, where live screen capture succeeds.

## 3. Antigravity (`agy`) MCP & Rules Configuration

Verified against `https://antigravity.google/docs/mcp.md` and `https://antigravity.google/docs/rules.md`:

- **MCP config locations**:
  - Canonical global config: `~/.gemini/config/mcp_config.json` (note: `~/.gemini/antigravity/mcp_config.json` also exists on this machine)
  - Workspace config: `<workspace>/.agents/mcp_config.json`
  - Plugin config: `<plugin-root>/mcp_config.json`
- **`mcpServers.<name>` supported fields**:
  - `command`, `args`, `env`, `cwd`, `disabled`, `enabledTools`, `disabledTools`, `tools.<name>.eager|background`, `timeoutSeconds` (defaults: `180s` tool call / `300s` connection).
- **Rules formatting (`rules/*.md`)**:
  - Files in `rules/*.md` require YAML frontmatter with a valid `trigger` (`always_on | model_decision | glob | manual`) and `description`, or they are silently discarded.
  - Standalone `AGENTS.md` / `GEMINI.md` files omit frontmatter.
- **Installed Python `mcp` SDK (`mcp==2.3.0`)**:
  - In `mcp==2.3.0` installed in `.venv`, `mcp.server.fastmcp.FastMCP` was renamed to `mcp.server.mcpserver.MCPServer`, so `server.py` imports `MCPServer` with a `FastMCP` fallback.

## 4. Gemini Coordinate Convention

Verified against `https://ai.google.dev/gemini-api/docs/computer-use.md.txt`:

- Official Gemini Computer Use (Gemini 4 Carbon/Argon/Neon/Hydrogen & 3.x, including `ENVIRONMENT_DESKTOP`) uses a normalized `0-1000` coordinate grid (`0-999` in action tables; reference implementation `int(x / 1000 * screen_width)`).
- **Custom MCP server nuance**: Because `agy-computer-use` is exposed as a custom MCP server rather than the built-in native `computer_use` tool, Gemini relies on tool schemas, descriptions, and screenshot metadata to interpret coordinates. `coordinate_mode = "normalized_1000"` is the default, and `"pixels"` is configurable.

## 5. Explicit Environment Gaps

- **macOS & Linux live hardware coverage**:
  - macOS Retina (`dpi_scale = 2.0`) and Linux X11 multi-monitor paths are mathematically covered in `coords.py` and unit-tested using simulated geometries.
  - They have **NOT** been live-tested on macOS or Linux hardware in this Windows workspace.
