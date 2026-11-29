"""Tests for agy_computer_use.lock (single-instance SessionLock and stale recovery)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import time

import psutil
import pytest

from agy_computer_use.killswitch import AbortState
from agy_computer_use.lock import (
    LockHolder,
    SessionLock,
    SessionLockHeldError,
    is_pid_alive,
    read_lock_holder,
)


def test_default_lock_path_uses_tempdir() -> None:
    lock = SessionLock("")
    assert lock.lock_path.name == "agy-computer-use.lock"
    assert lock.lock_path.parent.exists()


def test_second_instance_refused_with_holder_details(tmp_path: Path) -> None:
    lock_file = tmp_path / "session.lock"
    lock1 = SessionLock(
        lock_file,
        heartbeat_interval=5.0,
        pid=os.getpid(),
        hostname="workstation-a",
        pid_alive_fn=lambda _pid: True,
    )
    holder = lock1.acquire()
    try:
        assert lock1.is_held
        assert holder.pid == os.getpid()
        assert holder.hostname == "workstation-a"

        lock2 = SessionLock(
            lock_file,
            heartbeat_interval=5.0,
            pid=99999,
            hostname="workstation-b",
            pid_alive_fn=lambda _pid: True,
        )
        with pytest.raises(SessionLockHeldError) as exc_info:
            lock2.acquire()

        err = exc_info.value
        assert err.holder is not None
        assert err.holder.pid == os.getpid()
        assert err.holder.hostname == "workstation-a"
        assert err.lock_path == lock_file
        msg = str(err)
        assert str(os.getpid()) in msg
        assert "workstation-a" in msg
        assert holder.started_at in msg
    finally:
        lock1.release()

    assert not lock_file.exists()


def test_heartbeat_thread_updates_timestamp_while_held(tmp_path: Path) -> None:
    lock_file = tmp_path / "heartbeat.lock"
    now = [1000.0]

    def _clock() -> float:
        now[0] += 0.1
        return now[0]

    lock = SessionLock(
        lock_file,
        heartbeat_interval=0.05,
        stale_timeout=5.0,
        clock=_clock,
        pid_alive_fn=lambda _pid: True,
    )
    initial = lock.acquire()
    try:
        deadline = time.monotonic() + 1.5
        updated: LockHolder | None = None
        while time.monotonic() < deadline:
            current = read_lock_holder(lock_file)
            if current is not None and current.heartbeat > initial.heartbeat:
                updated = current
                break
            time.sleep(0.02)

        assert updated is not None
        assert updated.instance_id == lock.instance_id
        assert updated.started_at == initial.started_at
        assert updated.heartbeat > initial.heartbeat
    finally:
        lock.release()


def test_stale_lock_recovery_dead_pid(tmp_path: Path) -> None:
    lock_file = tmp_path / "dead_pid.lock"
    stale = LockHolder(
        pid=424242,
        hostname="old-host",
        started_at="2026-11-28T00:00:00+00:00",
        heartbeat=1000.0,
        heartbeat_iso="2026-11-28T00:00:00+00:00",
        instance_id="dead-instance",
    )
    lock_file.write_text(stale.model_dump_json(), encoding="utf-8")

    lock = SessionLock(
        lock_file,
        heartbeat_interval=5.0,
        stale_timeout=60.0,
        clock=lambda: 1001.0,
        pid_alive_fn=lambda pid: pid != 424242,
    )
    holder = lock.acquire()
    try:
        assert lock.is_held
        assert holder.instance_id == lock.instance_id
        assert read_lock_holder(lock_file) == holder
    finally:
        lock.release()


def test_stale_lock_recovery_expired_heartbeat_with_fake_clock(tmp_path: Path) -> None:
    lock_file = tmp_path / "expired_hb.lock"
    now = [100.0]

    lock1 = SessionLock(
        lock_file,
        heartbeat_interval=60.0,
        stale_timeout=10.0,
        pid=1111,
        hostname="host-1",
        clock=lambda: now[0],
        pid_alive_fn=lambda _pid: True,
    )
    lock1.acquire()
    try:
        # Advance clock past stale_timeout without a heartbeat update
        now[0] = 115.0

        lock2 = SessionLock(
            lock_file,
            heartbeat_interval=60.0,
            stale_timeout=10.0,
            pid=2222,
            hostname="host-2",
            clock=lambda: now[0],
            pid_alive_fn=lambda _pid: True,
        )
        holder2 = lock2.acquire()
        try:
            assert holder2.instance_id == lock2.instance_id
            assert lock2.is_held
            assert not lock1.is_held
        finally:
            lock2.release()
    finally:
        lock1.release()


@pytest.mark.parametrize("bad_content", ["{corrupt json", "", json.dumps({"pid": "bad"})])
def test_stale_lock_recovery_corrupt_file(tmp_path: Path, bad_content: str) -> None:
    lock_file = tmp_path / "corrupt.lock"
    lock_file.write_text(bad_content, encoding="utf-8")

    lock = SessionLock(lock_file, heartbeat_interval=5.0, pid_alive_fn=lambda _pid: True)
    holder = lock.acquire()
    try:
        assert lock.is_held
        assert holder.instance_id == lock.instance_id
    finally:
        lock.release()


def test_release_frees_lock_and_never_unlinks_another_owner(tmp_path: Path) -> None:
    lock_file = tmp_path / "ownership.lock"
    now = [100.0]

    lock1 = SessionLock(
        lock_file,
        heartbeat_interval=60.0,
        stale_timeout=5.0,
        pid=1001,
        clock=lambda: now[0],
        pid_alive_fn=lambda _pid: True,
    )
    lock1.acquire()

    # Simulate takeover after staleness
    now[0] = 110.0
    lock2 = SessionLock(
        lock_file,
        heartbeat_interval=60.0,
        stale_timeout=5.0,
        pid=1002,
        clock=lambda: now[0],
        pid_alive_fn=lambda _pid: True,
    )
    holder2 = lock2.acquire()

    # lock1 releasing must NOT remove lock2's lock file
    lock1.release()
    assert lock_file.exists()
    assert read_lock_holder(lock_file) == holder2
    assert lock2.is_held

    # lock2 releasing frees the lock cleanly for a third instance
    lock2.release()
    assert not lock_file.exists()

    with SessionLock(lock_file, heartbeat_interval=5.0, pid_alive_fn=lambda _pid: True) as lock3:
        assert lock3.is_held
    assert not lock_file.exists()


def test_abort_state_callback_releases_lock_immediately(tmp_path: Path) -> None:
    lock_file = tmp_path / "abort_release.lock"
    abort_state = AbortState()
    lock = SessionLock(lock_file, heartbeat_interval=5.0, pid_alive_fn=lambda _pid: True)
    lock.acquire()
    abort_state.register_release_callback(lock.release)

    assert lock.is_held
    assert lock_file.exists()

    abort_state.abort(reason="kill_switch", source="hotkey:esc")

    assert not lock_file.exists()
    assert not lock.is_held


def test_is_pid_alive_handles_current_invalid_and_psutil_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert not is_pid_alive(0)
    assert not is_pid_alive(-5)
    assert is_pid_alive(os.getpid())

    monkeypatch.setattr(psutil, "pid_exists", lambda _pid: True)

    class _AccessDeniedProc:
        def __init__(self, _pid: int) -> None:
            pass

        def status(self) -> str:
            raise psutil.AccessDenied(pid=123)

    monkeypatch.setattr(psutil, "Process", _AccessDeniedProc)
    assert is_pid_alive(123)

    class _NoSuchProc:
        def __init__(self, _pid: int) -> None:
            pass

        def status(self) -> str:
            raise psutil.NoSuchProcess(pid=123)

    monkeypatch.setattr(psutil, "Process", _NoSuchProc)
    assert not is_pid_alive(123)

    class _ZombieProc:
        def __init__(self, _pid: int) -> None:
            pass

        def status(self) -> str:
            return psutil.STATUS_ZOMBIE

    monkeypatch.setattr(psutil, "Process", _ZombieProc)
    assert not is_pid_alive(123)
