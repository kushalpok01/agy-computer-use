"""Tests for audit logging, Win32 password-field detection, secret redaction, and concurrency."""

from __future__ import annotations

import json
from pathlib import Path
import threading

import pytest

from agy_computer_use.audit import (
    AuditEntry,
    AuditLogger,
    FocusedFieldInfo,
    detect_password_context,
    inspect_focused_field_windows,
)


def test_jsonl_schema_and_persistence_across_entries(tmp_path: Path) -> None:
    log_path = tmp_path / "nested" / "logs" / "audit.jsonl"
    logger = AuditLogger(log_path, focused_field_fn=lambda: FocusedFieldInfo())

    assert logger.read_entries() == []

    e1 = logger.log_action(
        tool="click",
        app="notepad.exe",
        args={"x": 120.5, "y": 340.0, "button": "left"},
        result={"status": "ok", "action": "click"},
    )
    e2 = logger.log_action(
        tool="type_text",
        app="notepad.exe",
        args={"text": "hello world"},
        result={"status": "ok", "action": "type_text", "chars": 11},
        focused_override=FocusedFieldInfo(
            window_title="Untitled - Notepad",
            process_name="notepad.exe",
            control_class="RichEditD2DPT",
        ),
    )

    assert isinstance(e1, AuditEntry)
    assert isinstance(e2, AuditEntry)
    assert log_path.exists()

    raw_lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(raw_lines) == 2

    parsed_first = json.loads(raw_lines[0])
    assert set(parsed_first.keys()) == {
        "timestamp",
        "app",
        "tool",
        "args",
        "result",
        "redacted",
        "redaction_reason",
    }

    entries = logger.read_entries()
    assert len(entries) == 2
    assert entries[0].tool == "click"
    assert entries[0].app == "notepad.exe"
    assert entries[0].redacted is False
    assert entries[1].tool == "type_text"
    assert entries[1].args["text"] == "hello world"
    assert entries[1].redacted is False
    assert entries[1].redaction_reason is None


@pytest.mark.parametrize(
    "focused,expected_reason_substr",
    [
        (FocusedFieldInfo(has_password_style=True), "es_password_style"),
        (FocusedFieldInfo(password_char_code=0x25CF), "password_char_code"),
        (FocusedFieldInfo(process_name="1Password.exe"), "1password"),
        (FocusedFieldInfo(process_name="Bitwarden.exe"), "bitwarden"),
        (FocusedFieldInfo(process_name="KeePassXC.exe"), "keepass"),
        (FocusedFieldInfo(window_title="GitHub - Sign In"), "sign in"),
        (FocusedFieldInfo(window_title="Acme Portal Login"), "login"),
        (FocusedFieldInfo(window_title="Windows Security - Enter PIN"), "windows security"),
        (FocusedFieldInfo(control_class="PasswordBox"), "password"),
        (FocusedFieldInfo(control_text="Master Passphrase"), "passphrase"),
    ],
)
def test_password_redaction_for_focused_contexts(
    tmp_path: Path,
    focused: FocusedFieldInfo,
    expected_reason_substr: str,
) -> None:
    log_path = tmp_path / "audit.jsonl"
    logger = AuditLogger(log_path, focused_field_fn=lambda: focused)
    secret = "CorrectHorseBatteryStaple!99"

    entry = logger.log_action(
        tool="type_text",
        app=focused.process_name or "app.exe",
        args={"text": secret},
        result={"status": "ok", "echoed": secret},
    )

    assert entry.redacted is True
    assert entry.redaction_reason is not None
    assert expected_reason_substr in entry.redaction_reason.lower()
    assert entry.args["text"] == f"[REDACTED: len={len(secret)}]"

    disk_text = log_path.read_text(encoding="utf-8")
    assert secret not in disk_text


@pytest.mark.parametrize(
    "secret_text",
    [
        "ghp_1234567890abcdefghijklmnopqrstuvwxyzABCD",
        "github_pat_11ABCDEFG_0123456789abcdefghijklmnopqrstuvwxyz",
        "sk-proj-abc1234567890xyzSecretKeyValue",
        "AIzaSyDummyGoogleApiKey1234567890abcd",
        "AKIAIOSFODNN7EXAMPLE",
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA...",
    ],
)
def test_secret_token_prefixes_redacted_without_password_window(
    tmp_path: Path,
    secret_text: str,
) -> None:
    log_path = tmp_path / "audit.jsonl"
    notepad = FocusedFieldInfo(
        window_title="notes.txt - Notepad",
        process_name="notepad.exe",
        control_class="Edit",
    )
    logger = AuditLogger(log_path, focused_field_fn=lambda: notepad)

    entry = logger.log_action(
        tool="type_text",
        app="notepad.exe",
        args={"text": secret_text},
        result={"status": "ok"},
    )

    assert entry.redacted is True
    assert entry.redaction_reason is not None
    assert entry.redaction_reason.startswith("secret_token:")
    assert entry.args["text"] == f"[REDACTED: len={len(secret_text)}]"

    disk_text = log_path.read_text(encoding="utf-8")
    assert secret_text not in disk_text


def test_single_printable_key_redacted_only_in_password_field(tmp_path: Path) -> None:
    log_path = tmp_path / "audit.jsonl"
    pw_field = FocusedFieldInfo(has_password_style=True, process_name="chrome.exe")
    normal_field = FocusedFieldInfo(window_title="notes.txt - Notepad", process_name="notepad.exe")
    logger = AuditLogger(log_path, focused_field_fn=lambda: normal_field)

    secret_char = "S"
    e_pw = logger.log_action(
        tool="key",
        app="chrome.exe",
        args={"combo": secret_char},
        result={"status": "ok"},
        focused_override=pw_field,
    )
    e_shortcut = logger.log_action(
        tool="key",
        app="chrome.exe",
        args={"combo": "ctrl+v"},
        result={"status": "ok"},
        focused_override=pw_field,
    )
    e_normal = logger.log_action(
        tool="key",
        app="notepad.exe",
        args={"combo": "a"},
        result={"status": "ok"},
    )

    assert e_pw.redacted is True
    assert e_pw.args["combo"] == "[REDACTED: len=1]"
    assert e_shortcut.redacted is False
    assert e_shortcut.args["combo"] == "ctrl+v"
    assert e_normal.redacted is False
    assert e_normal.args["combo"] == "a"


def test_normal_notepad_text_and_non_keyword_words_not_redacted(tmp_path: Path) -> None:
    log_path = tmp_path / "audit.jsonl"
    notepad = FocusedFieldInfo(
        window_title="shipping_notes_pseudo_quack.txt - Notepad",
        process_name="notepad.exe",
        control_class="Edit",
    )
    logger = AuditLogger(log_path, focused_field_fn=lambda: notepad)

    entry = logger.log_action(
        tool="type_text",
        app="notepad.exe",
        args={"text": "hello world task-1 ask-me"},
        result={"status": "ok"},
    )

    assert entry.redacted is False
    assert entry.redaction_reason is None
    assert entry.args["text"] == "hello world task-1 ask-me"
    assert detect_password_context(notepad, "hello world task-1") == (False, None)


def test_base64_image_payload_stripped_from_result_and_args(tmp_path: Path) -> None:
    log_path = tmp_path / "audit.jsonl"
    logger = AuditLogger(log_path, focused_field_fn=lambda: FocusedFieldInfo())

    fake_png_b64 = "iVBORw0KGgoAAAANSUhEUgAA" + ("A" * 4096)
    fake_data_uri = "data:image/jpeg;base64,/9j/" + ("B" * 2048)

    entry = logger.log_action(
        tool="screenshot",
        app="desktop",
        args={"preview": fake_data_uri},
        result={
            "status": "ok",
            "width": 1280,
            "height": 720,
            "image_base64": fake_png_b64,
            "content": [
                {"type": "text", "text": "captured"},
                {"type": "image", "data": fake_png_b64, "mime_type": "image/png"},
            ],
        },
    )

    disk_text = log_path.read_text(encoding="utf-8")
    assert len(disk_text) < 1000
    assert fake_png_b64 not in disk_text
    assert fake_data_uri not in disk_text
    assert entry.result["image_base64"].startswith("[BASE64_IMAGE_STRIPPED:")
    assert entry.result["content"][1]["data"].startswith("[BASE64_IMAGE_STRIPPED:")
    assert entry.result["content"][1]["mime_type"] == "image/png"
    assert entry.args["preview"].startswith("[BASE64_IMAGE_STRIPPED:")


def test_concurrent_multithread_writes_produce_valid_jsonl(tmp_path: Path) -> None:
    log_path = tmp_path / "concurrent_audit.jsonl"
    logger = AuditLogger(log_path, focused_field_fn=lambda: FocusedFieldInfo())

    num_threads = 12
    writes_per_thread = 25
    errors: list[BaseException] = []
    barrier = threading.Barrier(num_threads)

    def worker(tid: int) -> None:
        try:
            barrier.wait(timeout=5.0)
            for idx in range(writes_per_thread):
                logger.log_action(
                    tool="type_text",
                    app="notepad.exe",
                    args={"text": f"thread-{tid}-msg-{idx}"},
                    result={"status": "ok", "tid": tid, "idx": idx},
                )
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(num_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15.0)

    assert not errors
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == num_threads * writes_per_thread
    for line in lines:
        obj = json.loads(line)
        assert obj["tool"] == "type_text"

    entries = logger.read_entries()
    assert len(entries) == num_threads * writes_per_thread


def test_inspect_focused_field_windows_graceful_fallback() -> None:
    info = inspect_focused_field_windows()
    assert isinstance(info, FocusedFieldInfo)
