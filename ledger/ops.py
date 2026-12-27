"""M5 operations: online backup, restore drill and the daily anchor stub.

Nothing here sends, mails or posts anything. The backup uses SQLite's online
backup API (a WAL-safe, point-in-time copy), never a live file copy. The anchor
is a local, append-only record of every entity's chain head plus a UTC
timestamp; the off-box destination is a deliberate open decision, so the push
hook is a no-op unless a command is explicitly configured.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from .canonical import canonical_json, hash_ok
from .errors import OpsError
from .ids import utcnow_iso
from .store import LedgerStore, _row_to_event

ANCHOR_VERSION = 1


# --------------------------------------------------------------------- backup


def backup_db(db_path, dest_path, *, db_label: str = "backup") -> dict:
    """Copy the live database with SQLite's online backup API.

    Safe while the service is running: it takes a read transaction on the
    source, not a file copy, so a WAL checkpoint cannot tear it.
    """
    db_path = Path(db_path)
    dest_path = Path(dest_path)
    if not db_path.exists():
        raise OpsError(f"database does not exist: {db_path}")
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if dest_path.exists():
        dest_path.unlink()
    src = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        dest = sqlite3.connect(str(dest_path), isolation_level=None)
        try:
            src.backup(dest)
        finally:
            dest.close()
    finally:
        src.close()
    os.chmod(dest_path, 0o600)

    check = sqlite3.connect(str(dest_path))
    try:
        integrity = check.execute("PRAGMA integrity_check").fetchone()[0]
        events = check.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        entities = check.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    finally:
        check.close()
    if integrity != "ok":
        raise OpsError(f"backup integrity_check failed: {integrity}")
    return {
        "ok": True,
        "kind": db_label,
        "source": str(db_path),
        "path": str(dest_path),
        "events": events,
        "entities": entities,
        "at": utcnow_iso(),
    }


def latest_backup(backup_dir) -> Path | None:
    backup_dir = Path(backup_dir)
    if not backup_dir.is_dir():
        return None
    candidates = sorted(
        backup_dir.glob("ledger-*.db"), key=lambda p: p.stat().st_mtime
    )
    return candidates[-1] if candidates else None


def backup_name(at: str | None = None) -> str:
    stamp = (at or utcnow_iso()).replace(":", "").replace("-", "")
    return f"ledger-{stamp}.db"


def _read_only(path, *, immutable: bool = False) -> sqlite3.Connection:
    uri = f"file:{Path(path).as_posix()}?mode=ro"
    if immutable:
        # ``immutable=1`` promises SQLite the file cannot change: it opens no
        # ``-wal``/``-shm`` and takes no lock, so a backup can be read where the
        # directory is not writable. Only for a self-contained file (a finished
        # online backup), never for the live WAL database.
        uri += "&immutable=1"
    return sqlite3.connect(uri, uri=True)


def _schema_version(conn) -> int | None:
    """The applied migration version, or None if this is not a ledger database."""
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    if "schema_migrations" not in tables:
        return None
    row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
    return int(row[0])


def _ledger_content(conn) -> dict:
    """What must be equal between a backup and the live ledger, plus its chain.

    Returns the entity set and, per entity, the event count and the chain head
    hash. In the same read-only scan it re-verifies the chain (F32): every
    event's seal with ``hash_ok`` (the same check a store's ``verify_chain``
    uses), the ``prev`` link and an increasing ``seq``, so a file with an event
    altered below an unchanged head is caught. Read-only: only SELECTs, no
    store, no migration, no writer lock, no rewrite.
    """
    conn.row_factory = sqlite3.Row
    entities = [
        row[0] for row in conn.execute("SELECT entity FROM entities ORDER BY entity")
    ]
    heads: dict[str, str] = {}
    counts: dict[str, int] = {}
    chain_problems: list[str] = []
    current: str | None = None
    prev = ""
    last_seq: int | None = None
    broken = False
    for row in conn.execute("SELECT * FROM events ORDER BY entity, seq"):
        event = _row_to_event(row)
        entity = event["entity"]
        if entity != current:
            current, prev, last_seq, broken = entity, "", None, False
        seq = event["seq"]
        counts[entity] = counts.get(entity, 0) + 1
        heads[entity] = event["hash"]
        if broken:
            continue
        if last_seq is not None and seq <= last_seq:
            chain_problems.append(f"{entity}: sequence not increasing at seq {seq}")
            broken = True
        elif event["prev"] != prev:
            chain_problems.append(f"{entity}: prev link broken at seq {seq}")
            broken = True
        elif not hash_ok(event):
            chain_problems.append(f"{entity}: hash mismatch at seq {seq}")
            broken = True
        prev = event["hash"]
        last_seq = seq
    return {
        "entities": entities,
        "heads": heads,
        "counts": counts,
        "chain_problems": chain_problems,
    }


def chain_report(conn) -> dict:
    """Per-entity chain verification over a **read-only** connection.

    Reuses the read-only scan ``verify_backup`` uses (seal, ``prev`` link and
    increasing ``seq`` per entity), so a report can state each entity's chain
    result without opening a store, migrating, taking the writer lock or
    rewriting anything. ``conn`` must already be read-only.
    """
    content = _ledger_content(conn)
    problems = content["chain_problems"]
    by_entity: dict[str, list[str]] = {}
    for problem in problems:
        name = problem.split(":", 1)[0]
        by_entity.setdefault(name, []).append(problem)
    return {
        "ok": not problems,
        "entities": content["entities"],
        "heads": content["heads"],
        "counts": content["counts"],
        "problems": problems,
        "by_entity": by_entity,
        "checked": sum(content["counts"].values()),
    }


def verify_backup(backup_path, live_path, *, immutable_backup: bool = False) -> dict:
    """Prove a backup file is **this** live ledger's copy, at the live schema version.

    Read-only on both files, with no writer lock and no migration, so it never
    changes either file. Checks ``PRAGMA integrity_check``, the ledger tables,
    that the backup's migration version equals the live one, and that the backup
    is a content copy of this ledger: the same entities, the same per-entity
    chain head and the same event count. A valid file from a *different* ledger
    at the same version still fails, which is the whole point: the accepted file
    must be what we are about to migrate. If the live database cannot be read
    read-only the check fails closed, because a backup you cannot compare is a
    backup you cannot trust. It deliberately does not reuse ``restore_drill``,
    which opens the scratch copy with ``LedgerStore.open`` and so would migrate
    it and hide exactly the version difference this check exists to catch.
    """
    backup_path = Path(backup_path)
    live_path = Path(live_path)
    if not backup_path.exists():
        return {"ok": False, "error": f"backup does not exist: {backup_path}"}
    problems: list[str] = []
    backup_content = None
    backup_version = None
    events = None
    try:
        conn = _read_only(backup_path, immutable=immutable_backup)
        try:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                problems.append(f"integrity_check: {integrity}")
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            if "schema_migrations" in tables:
                backup_version = int(
                    conn.execute(
                        "SELECT COALESCE(MAX(version), 0) FROM schema_migrations"
                    ).fetchone()[0]
                )
            else:
                problems.append("not a ledger database (no schema_migrations)")
            if "events" in tables:
                events = int(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])
            else:
                problems.append("not a ledger database (no events table)")
            if {"events", "entities"} <= tables:
                backup_content = _ledger_content(conn)
        finally:
            conn.close()
    except sqlite3.DatabaseError as exc:
        return {
            "ok": False,
            "backup": str(backup_path),
            "error": f"not a readable SQLite database: {exc}",
        }
    # Read the live database read-only: no migrate, no writer lock, no change.
    live_content = None
    live_version = None
    try:
        live = _read_only(live_path)
        try:
            live_version = _schema_version(live)
            if live_version is None:
                problems.append("the live file is not a ledger database")
            live_tables = {
                row[0]
                for row in live.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            if {"events", "entities"} <= live_tables:
                live_content = _ledger_content(live)
            else:
                problems.append("the live ledger has no events/entities tables")
        finally:
            live.close()
    except sqlite3.DatabaseError as exc:
        return {
            "ok": False,
            "backup": str(backup_path),
            "error": f"cannot read the live ledger read-only: {exc}",
        }
    if (
        live_version is not None
        and backup_version is not None
        and backup_version != live_version
    ):
        problems.append(f"migration version {backup_version} != live {live_version}")
    content_matches = False
    if backup_content is not None and live_content is not None:
        same_entities = backup_content["entities"] == live_content["entities"]
        same_counts = backup_content["counts"] == live_content["counts"]
        same_heads = backup_content["heads"] == live_content["heads"]
        content_matches = same_entities and same_counts and same_heads
        if not same_entities:
            problems.append("entity set differs from the live ledger")
        if not same_counts:
            problems.append("event count differs from the live ledger")
        if not same_heads:
            problems.append("chain head differs from the live ledger")
    if backup_content is not None:
        problems.extend(
            f"backup chain: {p}" for p in backup_content["chain_problems"]
        )
    return {
        "ok": not problems,
        "backup": str(backup_path),
        "live": str(live_path),
        "backup_version": backup_version,
        "live_version": live_version,
        "events": events,
        "content_matches": content_matches,
        "problems": problems,
    }


# ------------------------------------------------------------ backup status


def backup_status(backup_path, live_path, *, immutable_backup: bool = False) -> dict:
    """Read-only status of one backup file, as the ops code already records it.

    Returns the file's name, UTC time and size, the per-entity chain head read
    from the backup itself (the same read-only scan ``verify_backup`` and
    ``chain_report`` use), and whether ``verify_backup`` accepts the file as
    **this** live ledger's copy. Nothing is written and no writer lock is taken.
    """
    backup_path = Path(backup_path)
    info = backup_path.stat()
    at = (
        datetime.fromtimestamp(info.st_mtime, tz=timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )
    conn = _read_only(backup_path, immutable=immutable_backup)
    try:
        chain = chain_report(conn)
    finally:
        conn.close()
    verified = verify_backup(
        backup_path, live_path, immutable_backup=immutable_backup
    )
    return {
        "ok": bool(chain["ok"] and verified.get("ok")),
        "backup": {
            "path": str(backup_path),
            "name": backup_path.name,
            "at": at,
            "bytes": int(info.st_size),
        },
        "chain": chain,
        "verified": {
            "ok": bool(verified.get("ok")),
            "content_matches": bool(verified.get("content_matches")),
            "backup_version": verified.get("backup_version"),
            "live_version": verified.get("live_version"),
            "problems": verified.get("problems", []),
        },
        "reason": None,
    }


# --------------------------------------------------------------- restore drill


def restore_drill(backup_path, scratch_path, *, migrations_dir) -> dict:
    """Restore a backup to a scratch path and verify chain and projection.

    This is the drill the design demands before anyone calls a backup a backup:
    a restored file is opened like a real store and must pass ``verify_chain``
    and ``verify_projection``.
    """
    restored = backup_db(backup_path, scratch_path, db_label="restore")
    store = LedgerStore.open(scratch_path, migrations_dir=migrations_dir)
    try:
        chain = store.verify_chain()
        projection = store.verify_projection()
    finally:
        store.close()
    ok = bool(chain["ok"] and projection["ok"])
    return {
        "ok": ok,
        "backup": str(backup_path),
        "restored_to": str(scratch_path),
        "events": restored["events"],
        "entities": restored["entities"],
        "chain": chain,
        "projection": projection,
        "at": utcnow_iso(),
    }


# --------------------------------------------------------------------- anchor


def anchor_digest(heads: dict, at: str) -> str:
    """One digest over every entity head plus the UTC timestamp."""
    body = {"v": ANCHOR_VERSION, "at": at, "heads": dict(heads)}
    return "sha256:" + hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


def compute_anchor(store: LedgerStore) -> dict:
    """Build one anchor record from every entity's chain head."""
    at = utcnow_iso()
    heads = {entity: store.chain_head(entity) for entity in store.list_entities()}
    return {
        "v": ANCHOR_VERSION,
        "at": at,
        "heads": heads,
        "digest": anchor_digest(heads, at),
    }


def write_anchor(record: dict, anchor_dir) -> Path:
    """Append one line to the append-only anchor file (never rewrite)."""
    anchor_dir = Path(anchor_dir)
    anchor_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(anchor_dir, 0o700)
    path = anchor_dir / "anchors.jsonl"
    line = json.dumps(record, sort_keys=True, separators=(",", ":"))
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    os.chmod(path, 0o600)
    return path


def _push(command: str, record: dict) -> tuple[bool, str]:
    """Run the configured manual push hook with the record on stdin.

    Disabled by default: leaving the off-box destination unset is the v1
    decision, and nothing is ever sent without an explicit command.
    """
    proc = subprocess.run(
        command,
        shell=True,
        input=json.dumps(record, sort_keys=True),
        text=True,
        capture_output=True,
    )
    detail = (proc.stdout + proc.stderr).strip()
    return proc.returncode == 0, detail[-500:]


def run_anchor(
    db_path,
    anchor_dir,
    *,
    migrations_dir,
    push_command: str | None = None,
) -> dict:
    """Read the heads, write the anchor, and optionally run the push hook."""
    store = LedgerStore.open(db_path, migrations_dir=migrations_dir, read_only=True)
    try:
        record = compute_anchor(store)
    finally:
        store.close()
    path = write_anchor(record, anchor_dir)
    record["file"] = str(path)
    record["pushed"] = False
    record["push_detail"] = None
    if push_command:
        pushed, detail = _push(push_command, record)
        record["pushed"] = pushed
        record["push_detail"] = detail
    return record


def verify_anchor(record: dict, store: LedgerStore) -> dict:
    """Recompute an anchor from the live heads and the recorded timestamp.

    The timestamp is taken from the anchor, not from now, so a matching head
    set reproduces the anchored digest exactly.
    """
    heads = {entity: store.chain_head(entity) for entity in store.list_entities()}
    current = anchor_digest(heads, record.get("at", ""))
    same = current == record.get("digest")
    return {
        "ok": same,
        "anchored_at": record.get("at"),
        "anchored_digest": record.get("digest"),
        "current_digest": current,
        "matches": same,
    }
