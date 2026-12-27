"""SQLite connection helpers.

One connection per operation, opened with the durability settings the design
requires (WAL + fsync) and ``BEGIN IMMEDIATE`` for every write. The store holds
an in-process lock plus a cross-process writer lock (M5) so the single-writer
invariant is not violated by threads or a second process.

Read-only connections (M5 ops: anchor and reads) open the file with SQLite's
``mode=ro`` URI and never create, checkpoint or write the database.
"""

from __future__ import annotations

import os
import sqlite3
import stat
from pathlib import Path

from .config import Config
from .errors import UnsafePath

# M5: the database and its WAL sidecars are owner-only, always.
_FILE_MODE = 0o600


def _refuse_unsafe_db_path(path: Path) -> None:
    """F15: do not open a writer database that is a symlink or special file.

    SQLite follows a symlink and can create or write its target, and ``chmod``
    in :func:`_secure` would follow it too. Refuse before ``sqlite3.connect``
    so the target is never touched. A missing file is the normal first-connect
    case and is allowed to be created.
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise UnsafePath(f"cannot inspect database path {path}: {exc}") from exc
    if stat.S_ISLNK(info.st_mode):
        raise UnsafePath(
            f"database path {path} is a symlink; refusing to follow it"
        )
    if not stat.S_ISREG(info.st_mode):
        raise UnsafePath(
            f"database path {path} is not a regular file; refusing it"
        )
    if info.st_nlink != 1:
        # F22: a hardlink is a regular file, so sqlite3 would open the shared
        # inode and could write it. Refuse before connect.
        raise UnsafePath(
            f"database path {path} has {info.st_nlink} hard links; refusing it"
        )


def _secure(path: Path) -> None:
    """chmod the database and any WAL sidecars to 0600, ignoring races."""
    for candidate in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
        try:
            os.chmod(candidate, _FILE_MODE)
        except FileNotFoundError:
            pass


def connect(
    db_path: Path | str,
    config: Config,
    *,
    read_only: bool = False,
) -> sqlite3.Connection:
    path = Path(db_path)
    timeout = config.busy_timeout_ms / 1000.0
    if read_only:
        uri = f"file:{path}?mode=ro"
        conn = sqlite3.connect(
            uri,
            uri=True,
            isolation_level=None,
            timeout=timeout,
        )
        conn.row_factory = sqlite3.Row
        try:
            conn.execute(f"PRAGMA busy_timeout={config.busy_timeout_ms}")
            conn.execute("PRAGMA query_only=ON")
        except BaseException:
            conn.close()
            raise
        return conn

    _refuse_unsafe_db_path(path)
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=timeout)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA journal_mode={config.journal_mode}")
        conn.execute(f"PRAGMA synchronous={config.synchronous}")
        conn.execute(f"PRAGMA busy_timeout={config.busy_timeout_ms}")
        conn.execute(
            "PRAGMA foreign_keys=" + ("ON" if config.foreign_keys else "OFF")
        )
        # Owner-only on the file and its sidecars (created by the PRAGMAs above).
        _secure(path)
    except BaseException:
        # F19: a corrupt file makes the PRAGMAs raise; close so the failed
        # open does not leave a second descriptor behind.
        conn.close()
        raise
    return conn
