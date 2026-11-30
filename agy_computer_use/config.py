"""Configuration loading and validation for agy-computer-use."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator


DEFAULT_EXCLUDED_PROCESSES: list[str] = [
    "antigravity.exe",
    "agy.exe",
]

PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent


def resolve_project_path(raw: Path | str) -> Path:
    """Resolve a relative path against PROJECT_ROOT while preserving absolute paths."""
    path = Path(raw)
    if path.is_absolute():
        return path
    return PROJECT_ROOT / path


class CaptureConfig(BaseModel):
    """Screen capture and coordinate mapping settings."""

    max_long_edge: int = Field(default=1280, gt=0)
    coordinate_mode: Literal["normalized_1000", "pixels"] = "normalized_1000"
    image_format: Literal["PNG", "JPEG", "WEBP"] = "JPEG"
    jpeg_quality: int = Field(default=80, ge=1, le=100)
    monitor_index: int = Field(default=0, ge=0)
    always_exclude_processes: list[str] = Field(
        default_factory=lambda: list(DEFAULT_EXCLUDED_PROCESSES)
    )

    @field_validator("image_format", mode="before")
    @classmethod
    def _normalize_image_format(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().upper()
        return value


class SafetyConfig(BaseModel):
    """Safety guardrails, window isolation, and audit settings."""

    killswitch_key: str = "esc"
    killswitch_secondary_combo: str = "ctrl+shift+q"
    max_actions_per_minute: int = Field(default=30, gt=0)
    max_approval_prompts_per_minute: int = Field(default=6, gt=0)
    max_actions_without_change: int = Field(default=5, gt=0)
    window_isolation_mode: Literal["mask", "hide", "off"] = "mask"
    lock_file: str = ""
    lock_heartbeat_seconds: float = Field(default=3.0, gt=0.0)
    lock_stale_seconds: float = Field(default=15.0, gt=0.0)
    auto_prompt_on_first_action: bool = True
    abort_reset_token_file: str = ""
    audit_log_path: str = "logs/audit.jsonl"
    startup_log_path: str = "logs/server_startup.log"


class InputConfig(BaseModel):
    """Input driver and pointer timing settings."""

    driver: str = "auto"
    dry_run: bool = True
    allow_unapproved: bool = False
    move_duration: float = Field(default=0.0, ge=0.0)
    drag_duration: float = Field(default=0.25, ge=0.0)
    drag_steps: int = Field(default=20, ge=1)
    type_chunk_size: int = Field(default=8, ge=1)
    type_chunk_delay: float = Field(default=0.015, ge=0.0)
    post_action_delay: float = Field(default=0.05, ge=0.0)
    batch_step_delay: float = Field(default=0.04, ge=0.0)


class DebugConfig(BaseModel):
    """Debug and diagnostic artifact settings."""

    save_screenshots: bool = False
    screenshots_dir: str = "logs/screenshots"


class AppConfig(BaseModel):
    """Top-level application configuration."""

    capture: CaptureConfig = Field(default_factory=CaptureConfig)
    safety: SafetyConfig = Field(default_factory=SafetyConfig)
    input: InputConfig = Field(default_factory=InputConfig)
    debug: DebugConfig = Field(default_factory=DebugConfig)


def resolve_config_path(path: Path | str | None = None) -> Path:
    """Resolve configuration file path from explicit arg, env var, or package default."""
    if path is not None:
        return Path(path)
    env_path = os.environ.get("AGY_CU_CONFIG", "").strip()
    if env_path:
        return Path(env_path)
    return Path(__file__).with_name("config.toml")


def load_config(path: Path | str | None = None) -> AppConfig:
    """Load and validate configuration from TOML."""
    config_path = resolve_config_path(path)
    with config_path.open("rb") as f:
        raw = tomllib.load(f)
    return AppConfig.model_validate(raw)
