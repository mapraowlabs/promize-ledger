"""Numbered, checksummed schema migrations.

Files are ``NNNN_name.sql`` under the migrations directory. Each is applied once
inside a single transaction (DDL and the bookkeeping row together). An applied
migration whose text changes afterwards is refused, because silently rewriting a
migration is how two databases drift apart.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from .errors import MigrationError
from .ids import utcnow_iso

_NAME_RE = re.compile(r"^(\d+)_(.+)\.sql$")

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    applied_at TEXT NOT NULL,
    checksum   TEXT NOT NULL
)
"""


def discover(migrations_dir: Path | str) -> list[tuple[int, str, Path]]:
    out: list[tuple[int, str, Path]] = []
    for path in sorted(Path(migrations_dir).glob("*.sql")):
        m = _NAME_RE.match(path.name)
        if not m:
            raise MigrationError(f"bad migration filename: {path.name}")
        out.append((int(m.group(1)), path.name, path))
    versions = [v for v, _, _ in out]
    if len(versions) != len(set(versions)):
        raise MigrationError("duplicate migration version number")
    return out


def _checksum(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def apply_migrations(conn, migrations_dir: Path | str) -> list[int]:
    """Apply every pending migration; return the versions applied this call."""
    conn.execute(_CREATE_TABLE)
    applied = {
        row["version"]: row["checksum"]
        for row in conn.execute("SELECT version, checksum FROM schema_migrations")
    }
    done: list[int] = []
    for version, name, path in discover(migrations_dir):
        sql = path.read_text(encoding="utf-8")
        checksum = _checksum(sql)
        if version in applied:
            if applied[version] != checksum:
                raise MigrationError(
                    f"migration {name} changed after it was applied"
                )
            continue
        safe_name = name.replace("'", "''")
        script = (
            "BEGIN IMMEDIATE;\n"
            f"{sql}\n"
            "INSERT INTO schema_migrations(version, name, applied_at, checksum) "
            f"VALUES ({version}, '{safe_name}', '{utcnow_iso()}', '{checksum}');\n"
            "COMMIT;"
        )
        try:
            conn.executescript(script)
        except Exception as exc:  # noqa: BLE001 - re-raised as a typed error
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise MigrationError(f"migration {name} failed: {exc}") from exc
        done.append(version)
    return done


def current_version(conn) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations"
    ).fetchone()
    return int(row["v"])
