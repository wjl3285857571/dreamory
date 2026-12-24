"""Cross-platform file locking with zero third-party dependencies.

Backend selection:
- Unix (macOS / Linux): ``fcntl.flock`` on a dedicated lock file.
- Windows: ``msvcrt.locking`` when available; falls back to an atomic
  ``O_CREAT | O_EXCL`` lock file with stale-lock recovery.

``force_backend`` ("fcntl" | "atomic") is exposed for deterministic testing on
any OS so the Windows fallback path is verified on macOS/Linux CI as well.
"""

from __future__ import annotations

import contextlib
import errno
import os
import time
from pathlib import Path
from typing import Iterator, Optional

try:  # Unix
    import fcntl  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

try:  # Windows
    import msvcrt  # type: ignore[import-not-found]
except ImportError:  # macOS / Linux
    msvcrt = None  # type: ignore[assignment]

DEFAULT_LOCK_TIMEOUT = 10.0
DEFAULT_STALE_SECONDS = 300.0
_POLL_INTERVAL = 0.02


def active_backend(force_backend: Optional[str] = None) -> str:
    """Return the lock backend name that will be used on this platform."""
    if force_backend in ("fcntl", "msvcrt", "atomic"):
        if force_backend == "fcntl" and fcntl is None:
            return "atomic"
        if force_backend == "msvcrt" and msvcrt is None:
            return "atomic"
        return force_backend
    if fcntl is not None:
        return "fcntl"
    if msvcrt is not None:  # pragma: no cover - Windows
        return "msvcrt"
    return "atomic"


def _is_stale(lock_path: Path, stale_seconds: float) -> bool:
    try:
        age = time.time() - lock_path.stat().st_mtime
        return age >= stale_seconds
    except OSError:
        return False


@contextlib.contextmanager
def _atomic_lock(
    lock_path: Path,
    *,
    timeout: float,
    stale_seconds: float,
) -> Iterator[Path]:
    """Portable lock via atomic ``O_CREAT | O_EXCL`` lock file."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.0, timeout)
    fd: Optional[int] = None
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    while True:
        try:
            fd = os.open(str(lock_path), flags, 0o600)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
            os.close(fd)
            fd = None
            break
        except OSError as exc:
            if exc.errno != errno.EEXIST:
                raise
            if stale_seconds > 0 and _is_stale(lock_path, stale_seconds):
                try:
                    lock_path.unlink()
                    continue
                except OSError:
                    pass
            if time.monotonic() >= deadline:
                raise TimeoutError(f"timed out acquiring atomic lock: {lock_path}") from exc
            time.sleep(_POLL_INTERVAL)
    try:
        yield lock_path
    finally:
        try:
            lock_path.unlink()
        except OSError:
            pass


@contextlib.contextmanager
def file_lock(
    lock_path: Path | str,
    *,
    timeout: float = DEFAULT_LOCK_TIMEOUT,
    stale_seconds: float = DEFAULT_STALE_SECONDS,
    force_backend: Optional[str] = None,
) -> Iterator[Path]:
    """Acquire an exclusive advisory lock on ``lock_path``.

    Guarantees parent directory creation and best-effort cleanup on exit.
    """
    path = Path(lock_path)
    backend = active_backend(force_backend)

    if backend == "atomic":
        with _atomic_lock(path, timeout=timeout, stale_seconds=stale_seconds) as locked:
            yield locked
        return

    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.0, timeout)

    if backend == "fcntl":
        fh = path.open("a+", encoding="utf-8")
        try:
            while True:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"timed out acquiring flock: {path}")
                    time.sleep(_POLL_INTERVAL)
            yield path
        finally:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            fh.close()
        return

    # Windows msvcrt fallback (falls back to atomic lock if locking fails)
    try:  # pragma: no cover - Windows
        fh = path.open("a+b")
        try:
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"timed out acquiring msvcrt lock: {path}")
                    time.sleep(_POLL_INTERVAL)
            yield path
        finally:
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            fh.close()
    except OSError:  # pragma: no cover - Windows fallback
        with _atomic_lock(path, timeout=timeout, stale_seconds=stale_seconds) as locked:
            yield locked
