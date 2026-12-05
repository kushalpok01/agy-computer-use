"""Tests for scripts/setup_device.py multi-device workspace & plugin configuration."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys


REPO_ROOT = Path(__file__).resolve().parent.parent
SETUP_SCRIPT = REPO_ROOT / "scripts" / "setup_device.py"


def _load_setup_module():
    spec = importlib.util.spec_from_file_location("setup_device", SETUP_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_fake_repo(
    tmp_path: Path,
    *,
    with_venv: bool = True,
    with_native_bin: bool = False,
    with_native_build: bool = False,
) -> tuple[Path, Path | None, Path | None]:
    repo = tmp_path / "agy-computer-use"
    (repo / "agy_computer_use").mkdir(parents=True)
    (repo / "rules").mkdir(parents=True)
    (repo / ".agents").mkdir(parents=True)

    py_exe: Path | None = None
    if with_venv:
        if sys.platform == "win32":
            py_exe = repo / ".venv" / "Scripts" / "python.exe"
        else:
            py_exe = repo / ".venv" / "bin" / "python"
        py_exe.parent.mkdir(parents=True)
        py_exe.write_text("", encoding="utf-8")

    native_exe: Path | None = None
    if with_native_bin:
        native_exe = repo / "bin" / "agy-computer-use.exe"
        native_exe.parent.mkdir(parents=True, exist_ok=True)
        native_exe.write_bytes(b"MZ")
    elif with_native_build:
        native_exe = repo / "native" / "build" / "agy-computer-use.exe"
        native_exe.parent.mkdir(parents=True, exist_ok=True)
        native_exe.write_bytes(b"MZ")

    (repo / "agy_computer_use" / "config.toml").write_text(
        "[input]\ndry_run = true\nallow_unapproved = false\n\n[debug]\nsave_screenshots = false\n",
        encoding="utf-8",
    )
    (repo / "rules" / "computer-use-rules.md").write_text(
        "---\ntrigger: always_on\ndescription: test\n---\n\n# Safety Rules\nAlways observe first.\n",
        encoding="utf-8",
    )
    (repo / ".agents" / "mcp_config.json").write_text(
        json.dumps({"mcpServers": {"agy-computer-use": {"command": "d:\\t\\.venv\\Scripts\\python.exe"}}}),
        encoding="utf-8",
    )
    return repo, py_exe, native_exe


def test_setup_device_prefers_native_binary_without_venv(tmp_path: Path) -> None:
    mod = _load_setup_module()
    repo, _, native_exe = _make_fake_repo(tmp_path, with_venv=False, with_native_bin=True)
    assert native_exe is not None

    # Dry-run mode with native binary (no .venv present at all)
    res_dry = mod.configure_device(repo_root=repo, use_plugin=False, live=False)
    assert res_dry["mode"] == "workspace"
    assert res_dry["runtime"] == "native"
    assert res_dry["live"] == "false"

    mcp_cfg = json.loads((repo / ".agents" / "mcp_config.json").read_text(encoding="utf-8"))
    entry = mcp_cfg["mcpServers"]["agy-computer-use"]
    assert Path(entry["command"]) == native_exe.resolve()
    assert entry["args"] == ["--dry-run"]
    assert len(entry["tools"]) == 17
    assert "draw_strokes" in entry["tools"]
    assert "launch_app" in entry["tools"]
    assert all(entry["tools"][t]["eager"] is True for t in mod.EAGER_TOOL_NAMES)

    # Live mode with native binary -> args == []
    res_live = mod.configure_device(repo_root=repo, use_plugin=False, live=True)
    assert res_live["runtime"] == "native"
    assert res_live["live"] == "true"

    mcp_cfg_live = json.loads((repo / ".agents" / "mcp_config.json").read_text(encoding="utf-8"))
    entry_live = mcp_cfg_live["mcpServers"]["agy-computer-use"]
    assert Path(entry_live["command"]) == native_exe.resolve()
    assert entry_live["args"] == []


def test_setup_device_use_python_flag_overrides_native(tmp_path: Path) -> None:
    mod = _load_setup_module()
    repo, py_exe, _ = _make_fake_repo(tmp_path, with_venv=True, with_native_bin=True)
    assert py_exe is not None

    res = mod.configure_device(repo_root=repo, use_plugin=False, live=True, use_python=True)
    assert res["runtime"] == "python"
    mcp_cfg = json.loads((repo / ".agents" / "mcp_config.json").read_text(encoding="utf-8"))
    entry = mcp_cfg["mcpServers"]["agy-computer-use"]
    assert Path(entry["command"]) == py_exe.resolve()
    assert entry["args"] == ["-m", "agy_computer_use.server"]
    assert len(entry["tools"]) == 17
    assert "draw_strokes" in entry["tools"]
    assert "launch_app" in entry["tools"]


def test_setup_device_workspace_dry_run_python_fallback(tmp_path: Path) -> None:
    mod = _load_setup_module()
    repo, py_exe, _ = _make_fake_repo(tmp_path, with_venv=True, with_native_bin=False)
    assert py_exe is not None

    res = mod.configure_device(repo_root=repo, use_plugin=False, live=False)
    assert res["mode"] == "workspace"
    assert res["runtime"] == "python"
    assert res["live"] == "false"

    mcp_cfg = json.loads((repo / ".agents" / "mcp_config.json").read_text(encoding="utf-8"))
    entry = mcp_cfg["mcpServers"]["agy-computer-use"]
    assert Path(entry["command"]) == py_exe.resolve()
    assert Path(entry["cwd"]) == repo.resolve()
    assert Path(entry["env"]["AGY_CU_CONFIG"]) == (repo / "agy_computer_use" / "config.toml").resolve()
    assert "--dry-run" in entry["args"]
    assert entry["tools"]["screenshot"]["eager"] is True
    assert entry["tools"]["draw_strokes"]["eager"] is True
    assert len(entry["tools"]) == 17
    assert all(entry["tools"][t]["eager"] is True for t in mod.EAGER_TOOL_NAMES)

    toml_text = (repo / "agy_computer_use" / "config.toml").read_text(encoding="utf-8")
    assert "dry_run = true" in toml_text
    assert "allow_unapproved = false" in toml_text
    assert (repo / ".agents" / "rules" / "computer-use-rules.md").is_file()


def test_setup_device_workspace_live_mode(tmp_path: Path) -> None:
    mod = _load_setup_module()
    repo, _, _ = _make_fake_repo(tmp_path, with_venv=True, with_native_bin=False)

    res = mod.configure_device(repo_root=repo, use_plugin=False, live=True)
    assert res["live"] == "true"

    mcp_cfg = json.loads((repo / ".agents" / "mcp_config.json").read_text(encoding="utf-8"))
    entry = mcp_cfg["mcpServers"]["agy-computer-use"]
    assert "--dry-run" not in entry["args"]

    toml_text = (repo / "agy_computer_use" / "config.toml").read_text(encoding="utf-8")
    assert "dry_run = false" in toml_text
    assert "allow_unapproved = false" in toml_text


def test_setup_device_global_plugin_install(tmp_path: Path) -> None:
    mod = _load_setup_module()
    repo, _, native_exe = _make_fake_repo(tmp_path, with_venv=False, with_native_bin=True)
    assert native_exe is not None
    fake_home = tmp_path / "home"

    res = mod.configure_device(
        repo_root=repo,
        use_plugin=True,
        live=True,
        home_dir=fake_home,
    )
    assert res["mode"] == "plugin"
    assert res["runtime"] == "native"
    assert res["removed_workspace_mcp"] == "true"

    plugin_dir = fake_home / ".gemini" / "config" / "plugins" / "agy-computer-use"
    manifest = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "agy-computer-use"
    assert len(manifest["suggestedPrompts"]) == 3

    mcp_cfg = json.loads((plugin_dir / "mcp_config.json").read_text(encoding="utf-8"))
    entry = mcp_cfg["mcpServers"]["agy-computer-use"]
    assert Path(entry["command"]) == native_exe.resolve()
    assert entry["args"] == []
    assert len(entry["tools"]) == 17

    agents_md = (plugin_dir / "rules" / "AGENTS.md").read_text(encoding="utf-8")
    assert not agents_md.startswith("---")
    assert "# Safety Rules" in agents_md

    # Workspace mcp_config.json removed to avoid duplicate server SessionLock race.
    assert not (repo / ".agents" / "mcp_config.json").exists()
