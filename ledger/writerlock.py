"""Cross-process single-writer lock (M5).

The store holds an exclusive ``flock`` on a sidecar file next to the database
for its whole lifetime. A second *process* that opens the same database in
normal (writer) mode is refused with :class:`WriterLocked` instead of racing
SQLite. Within one process several stores on the same resolved path share one
held lock, so in-process concurrency tests still work.

The lock is an operational guard, not a security boundary: a process that
deliberately opens the file with plain ``sqlite3`` can still write. v1 relies
on the service being the only writer by convention plus this explicit refusal.
Ops tools that only read (backup, anchor) open the store read-only and take no
lock.
"""

from __future__ import annotations

import os
import stat
import threading
from pathlib import Path

from .errors import WriterLocked

try:
    import fcntl  # POSIX only; v1 runs on Linux
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None

_LOCK_SUFFIX = ".writer.lock"

_registry_guard = threading.Lock()
_registry: dict[str, "_Held"] = {}


class _Held:
    __slots__ = ("path", "fd", "count")

    def __init__(self, path: str, fd: int) -> None:
        self.path = path
        self.fd = fd
        self.count = 0


def lock_path(db_path) -> Path:
    """The sidecar lock file for a database path."""
    return Path(str(db_path) + _LOCK_SUFFIX)


def _check_lock_path(path: Path) -> None:
    """F15: never follow a symlink or open a non-regular lock file.

    ``lstat`` catches an existing symlink or special file before any open, and
    ``O_NOFOLLOW`` on the open closes the race for one swapped in afterwards.
    Nothing is unlinked or rewritten; a bad path is only refused.
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise WriterLocked(f"cannot inspect writer lock {path}: {exc}") from exc
    if stat.S_ISLNK(info.st_mode):
        raise WriterLocked(f"writer lock {path} is a symlink; refusing to follow it")
    if not stat.S_ISREG(info.st_mode):
        raise WriterLocked(f"writer lock {path} is not a regular file; refusing it")
    if info.st_nlink != 1:
        # F22: a hardlink is a regular file to lstat and O_NOFOLLOW does not
        # apply, so opening it would flock, truncate and chmod the shared inode.
        raise WriterLocked(
            f"writer lock {path} has {info.st_nlink} hard links; refusing it"
        )


def _unlock_and_close(fd: int) -> None:
    if fcntl is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
    os.close(fd)


def _force_owner_only(fd: int, path: Path) -> None:
    """F13: force an existing lock file to 0600 and verify it with fstat.

    ``os.open(..., 0o600)`` only sets the mode on creation, so a lock file that
    already existed with looser bits would stay loose. After the flock is held,
    tighten the descriptor and confirm the mode; if it cannot be forced, the
    caller must not run with a looser lock.
    """
    try:
        os.fchmod(fd, 0o600)
    except OSError as exc:
        _unlock_and_close(fd)
        raise WriterLocked(
            f"cannot force writer lock {path} to mode 0600: {exc}"
        ) from exc
    mode = os.fstat(fd).st_mode & 0o777
    if mode != 0o600:
        _unlock_and_close(fd)
        raise WriterLocked(
            f"writer lock {path} is mode {oct(mode)}, not 0600; "
            "refusing to run with a loose lock"
        )


def acquire(db_path):
    """Take the writer lock for this process, or raise :class:`WriterLocked`."""
    key = str(Path(db_path).resolve())
    with _registry_guard:
        held = _registry.get(key)
        if held is not None:
            held.count += 1
            return held
        if fcntl is None:  # pragma: no cover - non-POSIX
            return None
        path = lock_path(key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            # F21: a missing parent under a read-only directory, or a parent
            # that is a regular file, is a typed refusal, not a raw OSError.
            raise WriterLocked(
                f"cannot create writer lock directory {path.parent}: {exc}"
            ) from exc
        _check_lock_path(path)
        try:
            fd = os.open(
                path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
            )
        except OSError as exc:
            # F14: a 0400 file (or any other open failure) is a typed refusal,
            # never a raw PermissionError. No descriptor is open here.
            raise WriterLocked(f"cannot open writer lock {path}: {exc}") from exc
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            raise WriterLocked(
                f"database {key} is already open for write by another process "
                f"(lock {path})"
            ) from exc
        _force_owner_only(fd, path)
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
        held = _Held(str(path), fd)
        held.count = 1
        _registry[key] = held
        return held


def release(db_path) -> None:
    """Drop one reference; release the file lock when the last one goes."""
    key = str(Path(db_path).resolve())
    with _registry_guard:
        held = _registry.get(key)
        if held is None:
            return
        held.count -= 1
        if held.count > 0:
            return
        del _registry[key]
        if fcntl is not None:
            try:
                fcntl.flock(held.fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(held.fd)

