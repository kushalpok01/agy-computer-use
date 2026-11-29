"""Single-instance session lock with PID/heartbeat staleness recovery."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
from typing import Any, Callable
import uuid

import psutil
from pydantic import BaseModel, ValidationError

logger = logging.getLogger(__name__)

_DEFAULT_LOCK_FILENAME = "agy-computer-use.lock"
_MAX_ACQUIRE_ATTEMPTS = 6


def _utc_iso(timestamp: float | None = None) -> str:
    if timestamp is None:
        dt = datetime.now(timezone.utc)
    else:
        dt = datetime.fromtimestamp(timestamp, tz=timezone.utc)
    return dt.isoformat()


class LockHolder(BaseModel):
    """Metadata describing the current owner of a session lock file."""

    pid: int
    hostname: str
    started_at: str
    heartbeat: float
    heartbeat_iso: str
    instance_id: str


class SessionLockHeldError(RuntimeError):
    """Raised when another active session already holds the session lock."""

    def __init__(self, holder: LockHolder | None, lock_path: Path) -> None:
        self.holder = holder
        self.lock_path = lock_path
        if holder is not None:
            message = (
                f"Session lock is already held at {lock_path} by "
                f"pid={holder.pid} hostname={holder.hostname!r} "
                f"started_at={holder.started_at}"
            )
        else:
            message = f"Session lock is already held at {lock_path}"
        super().__init__(message)


def is_pid_alive(pid: int) -> bool:
    """Return True if pid corresponds to a live, non-zombie process."""
    if pid <= 0:
        return False
    try:
        if not psutil.pid_exists(pid):
            return False
        proc = psutil.Process(pid)
        return proc.status() != psutil.STATUS_ZOMBIE
    except psutil.AccessDenied:
        return True
    except psutil.NoSuchProcess:
        return False
    except psutil.Error:
        return False


def read_lock_holder(lock_path: Path) -> LockHolder | None:
    """Read and validate LockHolder JSON from disk, returning None on any error."""
    try:
        raw = lock_path.read_text(encoding="utf-8")
    except OSError:
        return None

    if not raw.strip():
        return None

    try:
        data = json.loads(raw)
        return LockHolder.model_validate(data)
    except (json.JSONDecodeError, ValidationError, TypeError, ValueError):
        return None


class SessionLock:
    """File-backed single-instance lock with daemon heartbeat and stale recovery."""

    def __init__(
        self,
        lock_path: Path | str | None = None,
        *,
        heartbeat_interval: float = 3.0,
        stale_timeout: float = 15.0,
        pid: int | None = None,
        hostname: str | None = None,
        clock: Callable[[], float] = time.time,
        pid_alive_fn: Callable[[int], bool] | None = None,
    ) -> None:
        if heartbeat_interval <= 0:
            raise ValueError(f"heartbeat_interval must be > 0, got {heartbeat_interval}")
        if stale_timeout <= 0:
            raise ValueError(f"stale_timeout must be > 0, got {stale_timeout}")

        if lock_path is None or not str(lock_path).strip():
            resolved = Path(tempfile.gettempdir()) / _DEFAULT_LOCK_FILENAME
        else:
            resolved = Path(lock_path)

        self._lock_path = resolved
        self._heartbeat_interval = float(heartbeat_interval)
        self._stale_timeout = float(stale_timeout)
        self._pid = os.getpid() if pid is None else int(pid)
        self._hostname = socket.gethostname() if hostname is None else str(hostname)
        self._clock = clock
        self._pid_alive_fn = is_pid_alive if pid_alive_fn is None else pid_alive_fn
        self._instance_id = uuid.uuid4().hex

        self._op_lock = threading.RLock()
        self._stop_event = threading.Event()
        self._heartbeat_thread: threading.Thread | None = None
        self._held = False
        self._started_at: str | None = None

    @property
    def lock_path(self) -> Path:
        """Path to the lock file on disk."""
        return self._lock_path

    @property
    def instance_id(self) -> str:
        """Unique identifier for this SessionLock instance."""
        return self._instance_id

    @property
    def is_held(self) -> bool:
        """Return True if this instance currently owns the lock file."""
        with self._op_lock:
            if not self._held:
                return False
            holder = read_lock_holder(self._lock_path)
            if holder is None or holder.instance_id != self._instance_id:
                self._held = False
                return False
            return True

    def holder_info(self) -> LockHolder | None:
        """Return the current LockHolder parsed from the lock file, if any."""
        return read_lock_holder(self._lock_path)

    def _build_holder(self, now: float, started_at: str) -> LockHolder:
        return LockHolder(
            pid=self._pid,
            hostname=self._hostname,
            started_at=started_at,
            heartbeat=now,
            heartbeat_iso=_utc_iso(now),
            instance_id=self._instance_id,
        )

    def _is_existing_lock_stale(self, holder: LockHolder | None) -> bool:
        if not self._lock_path.exists():
            return True

        now = float(self._clock())
        if holder is None:
            try:
                raw = self._lock_path.read_text(encoding="utf-8")
            except OSError:
                return True
            if raw.strip():
                # Corrupt non-empty JSON/schema cannot represent an active lock.
                return True
            # Brief grace window in case another process just created the file and is writing.
            time.sleep(0.02)
            if read_lock_holder(self._lock_path) is not None:
                return False
            try:
                stat = self._lock_path.stat()
                return (time.time() - stat.st_mtime) > self._stale_timeout or stat.st_size == 0
            except OSError:
                return True

        if not self._pid_alive_fn(holder.pid):
            return True
        if (now - holder.heartbeat) > self._stale_timeout:
            return True
        return False

    def _try_remove_stale(self) -> None:
        try:
            self._lock_path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.debug("Could not unlink stale lock %s: %s", self._lock_path, exc)

    def _start_heartbeat_thread(self) -> None:
        self._stop_event.clear()
        thread = threading.Thread(
            target=self._heartbeat_loop,
            name=f"agy-lock-heartbeat-{self._instance_id[:8]}",
            daemon=True,
        )
        self._heartbeat_thread = thread
        thread.start()

    def _heartbeat_loop(self) -> None:
        while not self._stop_event.wait(timeout=self._heartbeat_interval):
            try:
                if not self.refresh_heartbeat():
                    break
            except Exception:
                logger.exception("Unexpected error refreshing session lock heartbeat")

    def acquire(self) -> LockHolder:
        """Atomically acquire the session lock, recovering stale locks if needed."""
        with self._op_lock:
            if self._held:
                existing = read_lock_holder(self._lock_path)
                if existing is not None and existing.instance_id == self._instance_id:
                    return existing
                self._held = False

            self._lock_path.parent.mkdir(parents=True, exist_ok=True)

            for _attempt in range(_MAX_ACQUIRE_ATTEMPTS):
                now = float(self._clock())
                started_at = _utc_iso(now)
                holder = self._build_holder(now, started_at)
                payload = holder.model_dump_json()

                try:
                    fd = os.open(
                        self._lock_path,
                        os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                        0o600,
                    )
                except FileExistsError:
                    existing = read_lock_holder(self._lock_path)
                    if self._is_existing_lock_stale(existing):
                        logger.info(
                            "Recovering stale session lock at %s (holder=%s)",
                            self._lock_path,
                            existing,
                        )
                        self._try_remove_stale()
                        continue
                    raise SessionLockHeldError(existing, self._lock_path)

                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as handle:
                        handle.write(payload)
                        handle.flush()
                except BaseException:
                    try:
                        self._lock_path.unlink()
                    except OSError:
                        pass
                    raise

                self._started_at = started_at
                self._held = True
                self._start_heartbeat_thread()
                return holder

            existing = read_lock_holder(self._lock_path)
            raise SessionLockHeldError(existing, self._lock_path)

    def refresh_heartbeat(self) -> bool:
        """Atomically update the lock heartbeat if this instance still owns it."""
        with self._op_lock:
            if not self._held:
                return False

            existing = read_lock_holder(self._lock_path)
            if existing is None or existing.instance_id != self._instance_id:
                self._held = False
                return False

            now = float(self._clock())
            updated = LockHolder(
                pid=self._pid,
                hostname=self._hostname,
                started_at=existing.started_at,
                heartbeat=now,
                heartbeat_iso=_utc_iso(now),
                instance_id=self._instance_id,
            )

            tmp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=self._lock_path.parent,
                    prefix=f".{self._lock_path.name}.",
                    suffix=".tmp",
                    delete=False,
                ) as tmp_file:
                    tmp_path = Path(tmp_file.name)
                    tmp_file.write(updated.model_dump_json())
                    tmp_file.flush()

                os.replace(tmp_path, self._lock_path)
                tmp_path = None
                return True
            except OSError as exc:
                logger.warning("Failed to refresh lock heartbeat at %s: %s", self._lock_path, exc)
                return False
            finally:
                if tmp_path is not None:
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass

    def release(self) -> None:
        """Stop heartbeat thread and remove the lock file only if owned by this instance."""
        with self._op_lock:
            self._stop_event.set()
            thread = self._heartbeat_thread
            self._heartbeat_thread = None

        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

        with self._op_lock:
            existing = read_lock_holder(self._lock_path)
            if existing is not None and existing.instance_id == self._instance_id:
                try:
                    self._lock_path.unlink()
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    logger.warning("Failed to remove lock file %s: %s", self._lock_path, exc)
            self._held = False

    def __enter__(self) -> SessionLock:
        self.acquire()
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.release()
