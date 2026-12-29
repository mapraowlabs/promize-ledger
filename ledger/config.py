"""Configuration for the ledger service.

Config is read from a TOML file (stdlib ``tomllib``) with an environment
override for the database path so one process per entity can be pointed at the
same store without editing the file.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_DB = "var/ledger.db"
DEFAULT_ANCHOR = "var/anchors"
DEFAULT_BACKUP = "var/backups"
DEFAULT_MIGRATIONS = "migrations"


def _resolve(base: Path, value: str) -> Path:
    p = Path(value)
    return p if p.is_absolute() else (base / p)


@dataclass(frozen=True)
class Config:
    db_path: Path
    migrations_dir: Path
    anchor_dir: Path
    journal_mode: str = "WAL"
    synchronous: str = "FULL"
    busy_timeout_ms: int = 5000
    foreign_keys: bool = True
    max_events_per_read: int = 500
    max_items_per_read: int = 200
    # M3 localhost MCP surface. Bound to loopback only; v1 has no public endpoint.
    server_host: str = "127.0.0.1"
    server_port: int = 8787
    server_name: str = "promize-ai-ledger"
    # M4: HMAC key file the ledger verifies approval tokens with. 0600, outside
    # the database. None means gated writes are refused (fail closed).
    approval_key_file: Path | None = None
    # M5 ops.
    single_writer: bool = True
    backup_dir: Path | None = None
    anchor_push_command: str | None = None
    # M7 read receipt: a writer's successful write needs a successful read by
    # the same principal in the same entity inside the window. On by default;
    # a config may set `[read_receipt] enabled = false`.
    read_receipt_enabled: bool = True
    read_receipt_window_seconds: int = 900
    # M8 read before acting: also require a recent successful read of the
    # shared scope (entity `all`) before any write. On by default for the trial.
    read_receipt_require_shared: bool = True
    # M8 shared scope: the neutral cross-entity entity, and which entities may
    # write it. `write_entities` holds entity **display names** from config, and
    # defaults to empty (fail closed): no entity may write the shared scope
    # until an operator lists their own fleet's names in
    # `[shared_scope] write_entities`.
    shared_scope_name: str = "all"
    shared_scope_write_entities: tuple[str, ...] = ()
    # M9 admin: principals allowed to rename an entity through the door,
    # globally. Entries are principal **ids** (``prn_...``); a legacy **name**
    # entry is tolerated only when it resolves to exactly one live principal,
    # and zero or several matches fail the gate closed (F-M9-1). v1 grants
    # admin only here; the per-entity `entities.policy.admins` list is honoured
    # by `AccessLayer._is_admin` but has no grant command yet, so it is
    # ungrantable in v1 (a known gap).
    admin_principals: tuple[str, ...] = ()

    @classmethod
    def defaults(cls, base: Path | str | None = None) -> "Config":
        base = Path(base) if base else Path.cwd()
        return cls(
            db_path=base / DEFAULT_DB,
            migrations_dir=base / DEFAULT_MIGRATIONS,
            anchor_dir=base / DEFAULT_ANCHOR,
            backup_dir=base / DEFAULT_BACKUP,
        )

    @classmethod
    def load(cls, path: Path | str | None = None, base: Path | str | None = None) -> "Config":
        """Load config from ``path`` (optional) relative to ``base``.

        Precedence: explicit env var ``LEDGER_DB`` > TOML ``store.db_path`` >
        built-in default. Paths in the file are resolved against ``base``.
        """
        base = Path(base) if base else Path.cwd()
        data: dict = {}
        if path is not None:
            p = Path(path)
            if p.exists():
                with p.open("rb") as fh:
                    data = tomllib.load(fh)

        store = data.get("store", {})
        read = data.get("read", {})
        anchor = data.get("anchor", {})
        server = data.get("server", {})
        approval = data.get("approval", {})
        backup = data.get("backup", {})
        receipt = data.get("read_receipt", {})
        shared = data.get("shared_scope", {})
        admin = data.get("admin", {})
        misc = data.get("paths", {})

        db = os.environ.get("LEDGER_DB") or store.get("db_path", DEFAULT_DB)
        migrations = misc.get("migrations_dir", DEFAULT_MIGRATIONS)
        anchor_dir = anchor.get("dir", DEFAULT_ANCHOR)
        backup_dir = backup.get("dir", DEFAULT_BACKUP)

        return cls(
            db_path=_resolve(base, str(db)),
            migrations_dir=_resolve(base, str(migrations)),
            anchor_dir=_resolve(base, str(anchor_dir)),
            backup_dir=_resolve(base, str(backup_dir)),
            single_writer=bool(store.get("single_writer", True)),
            anchor_push_command=(anchor.get("push_command") or None),
            journal_mode=str(store.get("journal_mode", "WAL")),
            synchronous=str(store.get("synchronous", "FULL")),
            busy_timeout_ms=int(store.get("busy_timeout_ms", 5000)),
            foreign_keys=bool(store.get("foreign_keys", True)),
            max_events_per_read=int(read.get("max_events_per_read", 500)),
            max_items_per_read=int(read.get("max_items_per_read", 200)),
            server_host=str(server.get("host", "127.0.0.1")),
            server_port=int(server.get("port", 8787)),
            server_name=str(server.get("name", "promize-ai-ledger")),
            approval_key_file=(
                _resolve(base, str(approval["key_file"]))
                if approval.get("key_file")
                else None
            ),
            read_receipt_enabled=bool(receipt.get("enabled", True)),
            read_receipt_window_seconds=int(receipt.get("window_seconds", 900)),
            read_receipt_require_shared=bool(receipt.get("require_shared", True)),
            shared_scope_name=str(shared.get("name", "all")),
            shared_scope_write_entities=tuple(shared.get("write_entities", ()) or ()),
            admin_principals=tuple(admin.get("principals", ()) or ()),
        )
