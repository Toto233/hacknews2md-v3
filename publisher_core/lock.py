"""Atomic single-writer locks and Windows-safe atomic file writes."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any


class LockError(RuntimeError):
    """Raised when a single-writer lock cannot be acquired."""


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return True
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def replace_with_retry(src: Path, dst: Path, *, attempts: int = 4, delay: float = 0.05) -> None:
    """Atomically replace *dst* with *src*, retrying brief Windows sharing locks."""
    for attempt in range(attempts):
        try:
            os.replace(str(src), str(dst))
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay * (attempt + 1))


def atomic_write_text(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    """Write text atomically via sibling temporary file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(f"{path.suffix}.tmp")
    tmp_path.write_text(text, encoding=encoding)
    replace_with_retry(tmp_path, path)


def atomic_write_json(path: Path, payload: Any, *, indent: int = 2) -> None:
    """Write JSON atomically via sibling temporary file."""
    serialized = json.dumps(payload, ensure_ascii=False, indent=indent) + "\n"
    atomic_write_text(path, serialized, encoding="utf-8")


def read_lock_info(lock_path: Path) -> dict[str, Any] | None:
    """Return parsed lock metadata if present and readable."""
    if not lock_path.is_file():
        return None
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def release_stale_lock(lock_path: Path, *, force: bool = False) -> bool:
    """Remove a lock file if its owning PID is dead (or *force* is True)."""
    if not lock_path.exists():
        return False
    info = read_lock_info(lock_path)
    pid = int(info.get("pid", 0)) if info else 0
    if not force and pid and _pid_is_alive(pid):
        raise LockError(f"Lock is held by active PID {pid}: {lock_path}")
    try:
        lock_path.unlink(missing_ok=True)
        return True
    except OSError as exc:
        raise LockError(f"Failed to remove lock {lock_path}: {exc}") from exc


@contextmanager
def file_lock(lock_path: Path, *, stale_seconds: int = 7200) -> Iterator[Path]:
    """Acquire an exclusive atomic lock file using O_CREAT | O_EXCL."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {"pid": os.getpid(), "acquired_at": datetime.now().isoformat()},
        ensure_ascii=False,
    )
    for attempt in range(2):
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if attempt == 0:
                info = read_lock_info(lock_path)
                pid = int(info.get("pid", 0)) if info else 0
                age = time.time() - lock_path.stat().st_mtime if lock_path.exists() else 0
                if (pid and not _pid_is_alive(pid)) or age > stale_seconds:
                    try:
                        lock_path.unlink(missing_ok=True)
                        continue
                    except OSError:
                        pass
            info = read_lock_info(lock_path)
            holder = f"PID {info.get('pid')}" if info and info.get("pid") else "another process"
            raise LockError(f"Active lock held by {holder}: {lock_path}") from None
        else:
            try:
                os.write(fd, payload.encode("utf-8"))
            finally:
                os.close(fd)
            break

    try:
        yield lock_path
    finally:
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass
