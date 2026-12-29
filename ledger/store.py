"""The core append-only store (M1).

Truth is the ``events`` table. ``items`` is a projection recomputed from events
inside the same transaction as the append, so a reader never sees a write half
applied. Every event is chained per entity and sealed with a canonical hash.

There is deliberately no ``update_event`` or ``delete_event``. Edit and delete
are refused twice: by the SQLite triggers that ship with the schema and by the
absence of any method that could issue them.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from . import SCHEMA_VERSION
from .canonical import canonical_json, event_hash, hash_ok
from .config import Config
from .db import connect as _connect
from .errors import (
    AmbiguousAdminRef,
    ApprovalDenied,
    ApprovalRequired,
    DuplicateItem,
    InvalidEvent,
    LedgerError,
    StaleHead,
    StaleWrite,
    UnknownEntity,
    UnknownEventType,
    UnknownItem,
    UnsafePath,
)
from . import approval
from . import writerlock
from .ids import new_id, utcnow_iso
from . import rules
from . import stats as _stats
from .migrations import apply_migrations

_DEFAULT_MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


class LedgerStore:
    """Owns one SQLite file. Use :meth:`open` to create/migrate and return one."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        config: Config | None = None,
        migrations_dir: Path | str | None = None,
        approval_key: bytes | None = None,
        take_writer_lock: bool = True,
        read_only: bool = False,
    ) -> None:
        self.db_path = Path(db_path)
        if config is not None:
            self.config = config
        else:
            migrations = Path(migrations_dir) if migrations_dir else _DEFAULT_MIGRATIONS
            self.config = Config(
                db_path=self.db_path,
                migrations_dir=migrations,
                anchor_dir=self.db_path.parent / "anchors",
            )
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            # F21: same class as the lock directory: a raw PermissionError or
            # FileExistsError from mkdir must not escape.
            raise UnsafePath(
                f"cannot create database directory {self.db_path.parent}: {exc}"
            ) from exc
        self._lock = threading.RLock()
        self.read_only = read_only
        # M5: one process owns the write connection. A second process that opens
        # the same database in writer mode is refused with WriterLocked.
        self._writer_lock = None
        if not read_only and take_writer_lock and self.config.single_writer:
            self._writer_lock = writerlock.acquire(self.db_path)
        # M4: the HMAC key used to verify approval tokens. None means gated
        # writes are refused, which is the fail-closed default.
        self.approval_key = (
            approval_key if approval_key is not None else self._load_approval_key()
        )

    @property
    def write_lock(self) -> threading.RLock:
        """The one lock that serialises writes in this process.

        The access layer (M2) takes it too, so admin writes (mint/rotate/
        revoke) and event appends cannot interleave.
        """
        return self._lock

    # ------------------------------------------------------------------ setup

    @classmethod
    def open(
        cls,
        db_path: Path | str,
        *,
        config: Config | None = None,
        migrations_dir: Path | str | None = None,
        approval_key: bytes | None = None,
        take_writer_lock: bool = True,
        read_only: bool = False,
    ) -> "LedgerStore":
        store = cls(
            db_path,
            config=config,
            migrations_dir=migrations_dir,
            approval_key=approval_key,
            take_writer_lock=take_writer_lock,
            read_only=read_only,
        )
        if not read_only:
            # F19: the writer lock is taken in __init__, so a failure anywhere in
            # migrate()/connect() must release it, or the lock and its descriptor
            # leak for the process lifetime and the caller cannot retry.
            try:
                store.migrate()
            except BaseException:
                store.close()
                raise
        return store

    def _connect(self) -> sqlite3.Connection:
        return _connect(
            self.db_path,
            self.config,
            read_only=self.read_only,
        )

    def close(self) -> None:
        """Release the cross-process writer lock, if this store took it."""
        if self._writer_lock is not None:
            writerlock.release(self.db_path)
            self._writer_lock = None

    def migrate(self) -> list[int]:
        conn = self._connect()
        try:
            return apply_migrations(conn, self.config.migrations_dir)
        finally:
            conn.close()

    # -------------------------------------------------------------- selection

    def create_entity(
        self,
        name: str,
        *,
        actor: str,
        entity_id: str | None = None,
        policy: dict | None = None,
    ) -> str:
        """Minimal admin bootstrap for M1; M2 turns this into the admin CLI."""
        if not isinstance(name, str) or not name.strip():
            raise InvalidEvent("entity name required")
        eid = entity_id or new_id("ent")
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                # One live entity per name (verification F-M8-1): the shared-write
                # boundary compares a *name* with `[shared_scope] write_entities`,
                # so a second live entity sharing that name under another id would
                # inherit its right to write `all`. Checked inside the write
                # transaction, on
                # the same lock, so two concurrent creates cannot both pass;
                # there is no UNIQUE index because that would need a migration.
                # A revoked entity frees its name.
                taken = conn.execute(
                    "SELECT entity FROM entities "
                    "WHERE name = ? AND revoked_at IS NULL",
                    (name,),
                ).fetchone()
                if taken is not None:
                    raise InvalidEvent(
                        f"entity name {name!r} is already in use by {taken[0]}; "
                        "names are unique among live entities"
                    )
                conn.execute(
                    "INSERT INTO entities(entity, name, policy, created_at, created_by) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (eid, name, canonical_json(policy or {}), utcnow_iso(), actor),
                )
                self._audit(conn, actor, "entity.create", scope=eid, detail={"name": name})
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
        return eid

    def rename_entity(self, entity_ref: str, new_name: str, *, actor: str) -> dict:
        """Rename the display name of a live entity; metadata only.

        ``entity_ref`` is the entity id or its current live name. Only the
        ``name`` column changes: the entity id, its principals, their keys, its
        items and its chain are untouched, and no migration runs. The new name
        is trimmed, so a padded name cannot shadow another live entity. Refuses
        an unknown/revoked entity, a blank new name, a name already used by
        another live entity (the same uniqueness rule as ``entity.create``,
        checked inside the same ``BEGIN IMMEDIATE`` transaction), and the
        reserved name ``all`` for the shared scope. Idempotent when the new
        name equals the current one: no row is written and no audit row is
        added. A real change writes one ``entity.rename`` audit row.
        """
        if not isinstance(new_name, str) or not new_name.strip():
            raise InvalidEvent("new entity name required")
        new_name = new_name.strip()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                eid = self._resolve_entity_id(conn, entity_ref)
                current = conn.execute(
                    "SELECT name FROM entities WHERE entity = ?", (eid,)
                ).fetchone()["name"]
                if current == new_name:
                    result = {
                        "entity": eid,
                        "name": new_name,
                        "previous_name": current,
                        "changed": False,
                    }
                else:
                    if new_name == "all":
                        raise InvalidEvent(
                            "entity name 'all' is reserved for the shared scope"
                        )
                    taken = conn.execute(
                        "SELECT entity FROM entities "
                        "WHERE name = ? AND revoked_at IS NULL",
                        (new_name,),
                    ).fetchone()
                    if taken is not None:
                        raise InvalidEvent(
                            f"entity name {new_name!r} is already in use by "
                            f"{taken[0]}; names are unique among live entities"
                        )
                    conn.execute(
                        "UPDATE entities SET name = ? WHERE entity = ?",
                        (new_name, eid),
                    )
                    self._audit(
                        conn,
                        actor,
                        "entity.rename",
                        scope=eid,
                        detail={"from": current, "to": new_name},
                    )
                    result = {
                        "entity": eid,
                        "name": new_name,
                        "previous_name": current,
                        "changed": True,
                    }
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
        return result

    def _resolve_entity_id(self, conn, ref: str) -> str:
        """Resolve an entity reference by id first, then by its live name."""
        row = conn.execute(
            "SELECT entity FROM entities WHERE entity = ? AND revoked_at IS NULL",
            (ref,),
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT entity FROM entities WHERE name = ? AND revoked_at IS NULL",
                (ref,),
            ).fetchone()
        if row is None:
            raise UnknownEntity(ref)
        return row["entity"]

    def create_principal(
        self,
        name: str,
        kind: str,
        *,
        actor: str,
        principal_id: str | None = None,
    ) -> str:
        """Minimal admin bootstrap for M1; M2 turns this into the admin CLI."""
        if kind not in ("agent", "human"):
            raise InvalidEvent("principal kind must be agent or human")
        pid = principal_id or new_id("prn")
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT INTO principals(principal, kind, name, created_at, created_by) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (pid, kind, name, utcnow_iso(), actor),
                )
                self._audit(
                    conn, actor, "principal.create", scope=pid, detail={"kind": kind}
                )
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
        return pid

    def _audit(self, conn, actor, action, *, scope=None, key_id=None, detail=None):
        conn.execute(
            "INSERT INTO admin_audit(audit_id, at, actor, action, scope, key_id, detail) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                new_id("aud"),
                utcnow_iso(),
                actor,
                action,
                scope,
                key_id,
                canonical_json(detail) if detail is not None else None,
            ),
        )

    # -------------------------------------------------------------- append

    def append_event(
        self,
        *,
        entity: str,
        actor: str,
        type: str,  # noqa: A002 - matches the field name in the design
        data: dict | None = None,
        item: str | None = None,
        source: str | None = None,
        idem: str | None = None,
        approval_token: str | None = None,
        expected_version: str | None = None,
        expected_head: str | None = None,
        batch_items: list[dict] | None = None,
        at: str | None = None,
    ) -> dict:
        """Append one event and rebuild the affected entity's projection.

        Returns the stored event mapping. Idempotent where the design requires
        it: a repeated ``idem`` returns the original event, a repeated open
        ``source`` returns the original open, and closing an already-closed item
        returns the original close event.

        A return that created nothing sets ``deduped: true`` on the mapping
        (the key is not stored; it is a response marker). A caller can then tell
        a genuine create from a silent no-op, which matters most for ``open``,
        where the reused ``source`` may already be closed.
        """
        payload = dict(data) if data else {}
        # entity and actor come from the key. A body copy is ignored and never
        # sealed into `data`, so a reader cannot mistake it for state while the
        # door's "ignore whatever the body claims" contract still holds.
        payload.pop("entity", None)
        payload.pop("actor", None)

        if not rules.is_known(type):
            raise UnknownEventType(type)
        rules.validate_data(type, payload)
        if source is not None and type != "item.opened":
            raise InvalidEvent("source is only meaningful on item.opened")
        # F3: `at` is the server clock. A caller-supplied value is ignored
        # below rather than honoured.

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")

                # Caller idempotency key: a retry returns the first event. The
                # key is scoped to the entity (F2), so the same key in another
                # entity cannot return this entity's event.
                if idem is not None:
                    row = self._one(
                        conn,
                        "SELECT * FROM events WHERE entity = ? AND actor = ? AND idem = ?",
                        (entity, actor, idem),
                    )
                    if row is not None:
                        conn.execute("COMMIT")
                        return _mark_deduped(_row_to_event(row))

                if not self._entity_exists(conn, entity):
                    raise UnknownEntity(entity)

                event_id = new_id("evt")

                # Unique source: a re-read of the same mail cannot open twice.
                if type == "item.opened" and source is not None:
                    row = self._one(
                        conn,
                        "SELECT * FROM events WHERE entity = ? AND source = ?",
                        (entity, source),
                    )
                    if row is not None:
                        conn.execute("COMMIT")
                        return _mark_deduped(_row_to_event(row))

                projection = rules.reduce_entity(
                    entity,
                    self._fetch_events(conn, entity),
                    self._fetch_batch_items(conn, entity),
                )

                relations: list[dict] = []
                approval_block: dict | None = None
                if type == "item.opened":
                    if expected_version is not None:
                        raise InvalidEvent("item.opened carries no expected_version")
                    if batch_items:
                        raise InvalidEvent("item.opened is not a batch event")
                    # F1: the first event invents the item id, so a
                    # caller-supplied one is ignored. Combined with the global
                    # UNIQUE(item) constraint, one id can never span two
                    # entities.
                    item = new_id("itm")
                    if self._item_exists_anywhere(conn, item):
                        raise DuplicateItem(item)

                elif type == "item.verified":
                    if item is not None:
                        raise InvalidEvent("a batch event carries no single item")
                    relations = self._validate_batch(
                        conn, entity, batch_items, projection
                    )
                    if "count" in payload and payload["count"] != len(relations):
                        raise InvalidEvent("item.verified count does not match items")
                    payload["count"] = len(relations)
                    if "at" not in payload:
                        payload["at"] = utcnow_iso()

                else:
                    if batch_items:
                        raise InvalidEvent(f"{type} is not a batch event")
                    if item is None:
                        raise InvalidEvent(f"{type} requires an item")
                    current = projection.get(item)
                    if current is None:
                        raise UnknownItem(item)

                    # Idempotent close: closing twice returns the original event.
                    if type == "item.closed" and current["status"] == "closed":
                        row = self._one(
                            conn,
                            "SELECT * FROM events WHERE entity = ? AND item = ? "
                            "AND type = 'item.closed' ORDER BY seq DESC LIMIT 1",
                            (entity, item),
                        )
                        conn.execute("COMMIT")
                        return _mark_deduped(_row_to_event(row))

                    # No current version, no write: the token must come from a
                    # read and is compared inside this write transaction.
                    if not expected_version:
                        raise StaleWrite(
                            f"item {item} needs the version token from a read"
                        )
                    if expected_version != rules.version_token(current):
                        raise StaleWrite(
                            f"item {item} moved since the caller read it "
                            f"(now rev {current['rev']})"
                        )

                    if rules.is_gated(type):
                        # F11b: a closed or terminal item cannot be authorised.
                        # Checked before the token is verified or its nonce
                        # consumed, so a refused authorise leaves nothing
                        # consumed and the same nonce can still be used later.
                        if type.endswith(".authorised") and current["status"] in (
                            "closed",
                            *rules.TERMINAL,
                        ):
                            raise InvalidEvent(
                                f"cannot authorise a {current['status']} item"
                            )
                        approval_block = self._authorise_gated(
                            conn,
                            event_id,
                            entity,
                            item,
                            type,
                            payload,
                            actor,
                            approval_token,
                        )
                    else:
                        if approval_token is not None:
                            raise InvalidEvent(f"{type} carries no approval token")
                        if type == "item.owner_set":
                            payload.setdefault("from", current["owner"])
                            if payload["from"] != current["owner"]:
                                raise InvalidEvent(
                                    "item.owner_set from does not match the projection"
                                )
                        rules.validate_transition(type, current, payload)

                # Allocate order and chain head inside the write transaction.
                seq = int(
                    conn.execute(
                        "SELECT COALESCE(MAX(seq), 0) + 1 FROM events"
                    ).fetchone()[0]
                )
                head_row = self._one(
                    conn,
                    "SELECT hash FROM events WHERE entity = ? "
                    "ORDER BY seq DESC LIMIT 1",
                    (entity,),
                )
                prev = head_row["hash"] if head_row is not None else ""
                if expected_head is not None and expected_head != prev:
                    raise StaleHead(
                        f"entity {entity} head is {prev or '<empty>'}, "
                        f"caller held {expected_head}"
                    )

                event = {
                    "seq": seq,
                    "id": event_id,
                    "at": utcnow_iso(),
                    "v": SCHEMA_VERSION,
                    "entity": entity,
                    "item": item,
                    "actor": actor,
                    "type": type,
                    "data": payload,
                    "prev": prev,
                    "approval": approval_block,
                }
                event["hash"] = event_hash(event)

                conn.execute(
                    "INSERT INTO events"
                    "(seq, id, at, v, entity, item, actor, type, data, source, idem, "
                    " prev, hash, approval) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        event["seq"],
                        event["id"],
                        event["at"],
                        event["v"],
                        event["entity"],
                        event["item"],
                        event["actor"],
                        event["type"],
                        canonical_json(payload),
                        source,
                        idem,
                        event["prev"],
                        event["hash"],
                        canonical_json(approval_block)
                        if approval_block is not None
                        else None,
                    ),
                )
                for rel in relations:
                    conn.execute(
                        "INSERT INTO event_items(event_id, item_id, expected_version) "
                        "VALUES (?, ?, ?)",
                        (event["id"], rel["item_id"], rel["expected_version"]),
                    )

                self._replace_projection(conn, entity)
                conn.execute("COMMIT")
                return event
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def _validate_batch(self, conn, entity, batch_items, projection) -> list[dict]:
        if not batch_items:
            raise InvalidEvent("item.verified needs at least one item")
        relations: list[dict] = []
        seen: set[str] = set()
        for entry in batch_items:
            if not isinstance(entry, dict):
                raise InvalidEvent("batch items must be objects")
            item_id = entry.get("item")
            if not isinstance(item_id, str) or not item_id:
                raise InvalidEvent("each batch item needs an item id")
            if item_id in seen:
                raise InvalidEvent(f"duplicate batch item {item_id}")
            seen.add(item_id)
            current = projection.get(item_id)
            if current is None:
                raise UnknownItem(item_id)
            expected = entry.get("expected_version")
            if not expected or expected != rules.version_token(current):
                raise StaleWrite(
                    f"item {item_id} moved since the caller read it "
                    f"(now rev {current['rev']})"
                )
            relations.append({"item_id": item_id, "expected_version": expected})
        return relations

    # -------------------------------------------------------------- approvals

    def _load_approval_key(self):
        path = self.config.approval_key_file
        if path is None:
            return None
        return approval.load_key(path)

    def _authorise_gated(
        self, conn, event_id, entity, item, event_type, data, actor, token
    ):
        """Verify and consume an approval, or check an outcome. In-transaction."""
        kind = event_type.split(".", 1)[0]
        if event_type.endswith(".authorised"):
            if not token:
                raise ApprovalRequired(f"{event_type} needs an approval token")
            if self.approval_key is None:
                raise ApprovalDenied("the approval key is not configured")
            payload = approval.verify_token(
                token,
                self.approval_key,
                entity=entity,
                item=item,
                type=event_type,
                action=data.get("action"),
                actor=actor,
            )
            if payload["approver"] == actor:
                raise ApprovalDenied("the approver must differ from the actor")
            known = self._one(
                conn,
                "SELECT 1 FROM principals WHERE principal = ? AND disabled_at IS NULL",
                (payload["approver"],),
            )
            if known is None:
                raise ApprovalDenied("unknown or disabled approver")
            self._consume_nonce(conn, payload, event_id)
            return {
                "token": token,
                "v": payload["v"],
                "alg": payload["alg"],
                "approver": payload["approver"],
                "digest": payload["action_digest"],
                "nonce": payload["nonce"],
                "issued_at": payload["issued_at"],
                "expires_at": payload["expires_at"],
            }

        if token is not None:
            raise InvalidEvent("a gated outcome event carries no approval token")
        self._check_outcome(
            conn, entity, item, kind, event_type, data.get("authorised_event_id")
        )
        return None

    def _consume_nonce(self, conn, payload, event_id):
        try:
            conn.execute(
                "INSERT INTO approval_nonces"
                "(nonce, entity, item, type, approver, consumed_at, event_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    payload["nonce"],
                    payload["entity"],
                    payload["item"],
                    payload["type"],
                    payload["approver"],
                    utcnow_iso(),
                    event_id,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise ApprovalDenied("approval token already used") from exc

    def _check_outcome(self, conn, entity, item, kind, event_type, authorised_id):
        if not authorised_id:
            raise InvalidEvent("a gated outcome event needs authorised_event_id")
        row = self._one(
            conn,
            "SELECT * FROM events WHERE id = ? AND entity = ? AND item = ?",
            (authorised_id, entity, item),
        )
        if row is None:
            raise InvalidEvent("no authorised event matches authorised_event_id")
        authorised = _row_to_event(row)
        if authorised["type"] != f"{kind}.authorised":
            raise InvalidEvent("authorised_event_id is not this kind's authorised")
        for other in conn.execute(
            "SELECT * FROM events WHERE entity = ? AND item = ?", (entity, item)
        ):
            event = _row_to_event(other)
            if event["type"] in (f"{kind}.executed", f"{kind}.failed") and (
                event["data"].get("authorised_event_id") == authorised_id
            ):
                raise InvalidEvent("this authorised action already has an outcome")

    # -------------------------------------------------------------- projection

    def _replace_projection(self, conn, entity: str) -> None:
        projection = rules.reduce_entity(
            entity,
            self._fetch_events(conn, entity),
            self._fetch_batch_items(conn, entity),
        )
        conn.execute("DELETE FROM items WHERE entity = ?", (entity,))
        for row in projection.values():
            conn.execute(
                "INSERT INTO items"
                "(item, entity, status, label, title, owner, due, kind, source, "
                " created_seq, last_seq, last_hash, rev, superseded_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row["item"],
                    row["entity"],
                    row["status"],
                    row["label"],
                    row["title"],
                    row["owner"],
                    row["due"],
                    row["kind"],
                    row["source"],
                    row["created_seq"],
                    row["last_seq"],
                    row["last_hash"],
                    row["rev"],
                    row["superseded_by"],
                ),
            )

    def rebuild_projection(self, entity: str | None = None) -> int:
        """Recompute ``items`` from events. The proof that events are truth."""
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                if entity is None:
                    entities = [
                        r["entity"]
                        for r in conn.execute(
                            "SELECT DISTINCT entity FROM events ORDER BY entity"
                        )
                    ]
                    conn.execute("DELETE FROM items")
                else:
                    entities = [entity]
                count = 0
                for ent in entities:
                    self._replace_projection(conn, ent)
                    count += len(self._fetch_events(conn, ent))
                conn.execute("COMMIT")
                return count
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def verify_projection(self, entity: str | None = None) -> dict:
        """Compare the stored projection with a fresh fold of the events."""
        conn = self._connect()
        try:
            entities = (
                [entity]
                if entity is not None
                else [
                    r["entity"]
                    for r in conn.execute("SELECT DISTINCT entity FROM events ORDER BY entity")
                ]
            )
            problems: list[dict] = []
            for ent in entities:
                expected = rules.reduce_entity(
                    ent,
                    self._fetch_events(conn, ent),
                    self._fetch_batch_items(conn, ent),
                )
                actual = {
                    r["item"]: dict(r)
                    for r in conn.execute(
                        "SELECT * FROM items WHERE entity = ?", (ent,)
                    )
                }
                for item_id, want in expected.items():
                    got = actual.get(item_id)
                    if got is None:
                        problems.append(
                            {"entity": ent, "item": item_id, "problem": "missing"}
                        )
                        continue
                    for field, value in want.items():
                        if got.get(field) != value:
                            problems.append(
                                {
                                    "entity": ent,
                                    "item": item_id,
                                    "field": field,
                                    "expected": value,
                                    "actual": got.get(field),
                                }
                            )
                for item_id in actual:
                    if item_id not in expected:
                        problems.append(
                            {"entity": ent, "item": item_id, "problem": "unexpected"}
                        )
            return {"ok": not problems, "problems": problems}
        finally:
            conn.close()

    # -------------------------------------------------------------- chain

    def verify_chain(self, entity: str | None = None) -> dict:
        """Walk each entity's chain: prev links, seals, and monotonic seq."""
        conn = self._connect()
        try:
            entities = (
                [entity]
                if entity is not None
                else [
                    r["entity"]
                    for r in conn.execute("SELECT DISTINCT entity FROM events ORDER BY entity")
                ]
            )
            problems: list[dict] = []
            checked = 0
            for ent in entities:
                prev = ""
                for row in conn.execute(
                    "SELECT * FROM events WHERE entity = ? ORDER BY seq", (ent,)
                ):
                    event = _row_to_event(row)
                    if event["prev"] != prev:
                        problems.append(
                            {
                                "entity": ent,
                                "seq": event["seq"],
                                "problem": "prev link broken",
                                "expected": prev,
                                "actual": event["prev"],
                            }
                        )
                        break
                    if not hash_ok(event):
                        problems.append(
                            {
                                "entity": ent,
                                "seq": event["seq"],
                                "problem": "hash mismatch",
                            }
                        )
                        break
                    prev = event["hash"]
                    checked += 1
            return {
                "ok": not problems,
                "checked": checked,
                "entities": len(entities),
                "problems": problems,
            }
        finally:
            conn.close()

    def list_entities(self) -> list[str]:
        conn = self._connect()
        try:
            return [
                r["entity"]
                for r in conn.execute("SELECT entity FROM entities ORDER BY entity")
            ]
        finally:
            conn.close()

    def list_entities_detail(self) -> list[dict]:
        """Entity metadata for the local admin CLI (never a secret)."""
        conn = self._connect()
        try:
            return [
                dict(r)
                for r in conn.execute(
                    "SELECT entity, name, policy, created_at, created_by, "
                    "revoked_at FROM entities ORDER BY created_at"
                )
            ]
        finally:
            conn.close()

    def list_principals(self) -> list[dict]:
        """Principal metadata for the local admin CLI (never a secret)."""
        conn = self._connect()
        try:
            return [
                dict(r)
                for r in conn.execute(
                    "SELECT principal, kind, name, created_at, created_by, "
                    "disabled_at FROM principals ORDER BY created_at"
                )
            ]
        finally:
            conn.close()

    def resolve_entity_ref(self, ref: str) -> str | None:
        """Resolve an entity id or live name to the id, or ``None``.

        One indexed primary-key read, then one name read. Returns ``None`` for
        an unknown or revoked entity, so a caller can attribute a refusal to
        the id it resolved, or fall back to the raw reference.
        """
        if not isinstance(ref, str):
            return None
        conn = self._connect()
        try:
            row = self._one(
                conn,
                "SELECT entity FROM entities WHERE entity = ? "
                "AND revoked_at IS NULL",
                (ref,),
            )
            if row is None:
                row = self._one(
                    conn,
                    "SELECT entity FROM entities WHERE name = ? "
                    "AND revoked_at IS NULL",
                    (ref,),
                )
        finally:
            conn.close()
        return row["entity"] if row else None

    def resolve_admin_ref(self, ref: str) -> str:
        """Resolve one admin config entry to exactly one live principal id.

        An entry that is a live principal **id** resolves to itself. Anything
        else is a legacy principal **name** and must match exactly one live
        principal; zero or several matches raise ``AmbiguousAdminRef`` naming
        the entry. This is the F-M9-1 fix: ``principals.name`` has no UNIQUE
        constraint, so a duplicate display name must never widen the admin
        capability, and a stale entry must fail the gate closed rather than
        silently disable it. No schema change; the resolution is the fix.
        """
        if not isinstance(ref, str):
            raise AmbiguousAdminRef(f"admin entry {ref!r} is not a string")
        conn = self._connect()
        try:
            row = self._one(
                conn,
                "SELECT principal FROM principals WHERE principal = ? "
                "AND disabled_at IS NULL",
                (ref,),
            )
            if row is not None:
                return row["principal"]
            rows = conn.execute(
                "SELECT principal FROM principals WHERE name = ? "
                "AND disabled_at IS NULL ORDER BY principal",
                (ref,),
            ).fetchall()
        finally:
            conn.close()
        if len(rows) == 1:
            return rows[0]["principal"]
        if not rows:
            raise AmbiguousAdminRef(
                f"admin entry {ref!r} is neither a live principal id nor a "
                "name that resolves to exactly one principal"
            )
        raise AmbiguousAdminRef(
            f"admin entry {ref!r} matches {len(rows)} principals by name; "
            "key the capability to the principal id"
        )

    def entity_policy(self, ref: str) -> dict:
        """The parsed policy of a live entity, by id or current name.

        Returns ``{}`` for an unknown or revoked entity, or for unreadable
        JSON, so a caller must treat ``{}`` as "no policy", never as an error.
        Read-only and uncached; the per-entity admin check is its only caller.
        """
        entity = self.resolve_entity_ref(ref)
        if entity is None:
            return {}
        conn = self._connect()
        try:
            row = self._one(
                conn,
                "SELECT policy FROM entities WHERE entity = ?",
                (entity,),
            )
        finally:
            conn.close()
        if row is None:
            return {}
        try:
            value = json.loads(row["policy"] or "{}")
        except (TypeError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def chain_head(self, entity: str) -> str:
        conn = self._connect()
        try:
            row = self._one(
                conn,
                "SELECT hash FROM events WHERE entity = ? ORDER BY seq DESC LIMIT 1",
                (entity,),
            )
            return row["hash"] if row else ""
        finally:
            conn.close()

    # -------------------------------------------------------------- reads

    def get_item(self, item_id: str) -> dict | None:
        conn = self._connect()
        try:
            row = self._one(conn, "SELECT * FROM items WHERE item = ?", (item_id,))
            return self._item_view(row) if row else None
        finally:
            conn.close()

    def get_item_in(self, entity: str, item_id: str) -> dict | None:
        """Entity-scoped lookup. F1: prefer this over `get_item`."""
        conn = self._connect()
        try:
            row = self._one(
                conn,
                "SELECT * FROM items WHERE entity = ? AND item = ?",
                (entity, item_id),
            )
            return self._item_view(row) if row else None
        finally:
            conn.close()

    def item_version(self, item_id: str) -> str | None:
        """Opaque token a caller must present on its next write."""
        item = self.get_item(item_id)
        return item["version_token"] if item else None

    def item_rev(self, item_id: str) -> int | None:
        item = self.get_item(item_id)
        return item["rev"] if item else None

    def list_items(
        self,
        entity: str | None = None,
        *,
        status: str | None = None,
        limit: int | None = None,
    ) -> list[dict]:
        sql = "SELECT * FROM items"
        clauses: list[str] = []
        params: list = []
        if entity is not None:
            clauses.append("entity = ?")
            params.append(entity)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY entity, item"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        conn = self._connect()
        try:
            return [self._item_view(r) for r in conn.execute(sql, params)]
        finally:
            conn.close()

    def list_items_page(
        self,
        entity: str | None = None,
        *,
        status: str | None = None,
        after: str | None = None,
        limit: int | None = None,
    ) -> list[dict]:
        """Cursor-friendly item listing, ordered by item id.

        Additive to M1: `list_items` keeps its old order and signature. Cursors
        need one global order, and item ids are unique and sortable.
        """
        sql = "SELECT * FROM items"
        clauses: list[str] = []
        params: list = []
        if entity is not None:
            clauses.append("entity = ?")
            params.append(entity)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if after is not None:
            clauses.append("item > ?")
            params.append(after)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY item"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        conn = self._connect()
        try:
            return [self._item_view(r) for r in conn.execute(sql, params)]
        finally:
            conn.close()

    def item_counts_by_entity(self) -> dict[str, dict[str, int]]:
        """Per-entity item counts for the read-only Entities view.

        One ``GROUP BY`` over the projection; no new table and no migration.
        ``total`` counts every status (open, blocked, closed, dropped), while
        ``open`` and ``closed`` count exactly those two, so blocked and dropped
        items appear in ``total`` only. An entity with no items is absent here;
        the caller supplies zeros.
        """
        conn = self._connect()
        try:
            counts: dict[str, dict[str, int]] = {}
            for row in conn.execute(
                "SELECT entity, status, COUNT(*) AS n FROM items "
                "GROUP BY entity, status"
            ):
                bucket = counts.setdefault(
                    row["entity"], {"open": 0, "closed": 0, "total": 0}
                )
                n = int(row["n"])
                bucket["total"] += n
                if row["status"] == "open":
                    bucket["open"] += n
                elif row["status"] == "closed":
                    bucket["closed"] += n
            return counts
        finally:
            conn.close()

    def pending_approvals(self, entity: str | None = None) -> list[dict]:
        """Gated ``authorised`` events that have no ``executed``/``failed`` yet.

        The queue is derived from the log, not stored: an event is pending while
        no outcome event names it. Read-only, and it never reads or verifies the
        approval token itself.
        """
        authorised = sorted(t for t in rules.GATED_TYPES if t.endswith(".authorised"))
        outcomes = sorted(t for t in rules.GATED_TYPES if not t.endswith(".authorised"))
        conn = self._connect()
        try:
            where = ""
            params: list = []
            if entity is not None:
                where = " AND entity = ?"
                params.append(entity)
            ap = ", ".join("?" for _ in authorised)
            events = [
                _row_to_event(r)
                for r in conn.execute(
                    f"SELECT * FROM events WHERE type IN ({ap}){where} ORDER BY seq",
                    (*authorised, *params),
                )
            ]
            done: set[str] = set()
            op = ", ".join("?" for _ in outcomes)
            for r in conn.execute(
                f"SELECT * FROM events WHERE type IN ({op}){where} ORDER BY seq",
                (*outcomes, *params),
            ):
                outcome = _row_to_event(r)
                ref = outcome["data"].get("authorised_event_id")
                if ref:
                    done.add(ref)
            return [event for event in events if event["id"] not in done]
        finally:
            conn.close()

    def approval_history(self, entity: str | None = None) -> list[dict]:
        """Consumed approvals (the append-only ``approval_nonces`` audit rows).

        Read-only. The row is the record that a verified token was consumed; the
        token itself is never stored.
        """
        sql = (
            "SELECT event_id, entity, item, type, approver, consumed_at "
            "FROM approval_nonces"
        )
        params: list = []
        if entity is not None:
            sql += " WHERE entity = ?"
            params.append(entity)
        sql += " ORDER BY consumed_at, event_id"
        conn = self._connect()
        try:
            return [dict(r) for r in conn.execute(sql, params)]
        finally:
            conn.close()

    def list_events(
        self,
        entity: str | None = None,
        *,
        item: str | None = None,
        after_seq: int = 0,
        limit: int | None = None,
    ) -> list[dict]:
        sql = "SELECT * FROM events WHERE seq > ?"
        params: list = [after_seq]
        if entity is not None:
            sql += " AND entity = ?"
            params.append(entity)
        if item is not None:
            sql += " AND item = ?"
            params.append(item)
        sql += " ORDER BY seq"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        conn = self._connect()
        try:
            return [_row_to_event(r) for r in conn.execute(sql, params)]
        finally:
            conn.close()

    def count_events(self, entity: str | None = None) -> int:
        conn = self._connect()
        try:
            if entity is None:
                return int(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM events WHERE entity = ?", (entity,)
                ).fetchone()[0]
            )
        finally:
            conn.close()

    def call_log_stats(self, *, since=None, bucket=_stats.DEFAULT_BUCKET, now=None) -> dict:
        """Aggregate call-log counts by time bucket (M6 `stats`). Read-only."""
        conn = self._connect()
        try:
            return _stats.compute(conn, since=since, bucket=bucket, now=now)
        finally:
            conn.close()

    # -------------------------------------------------------------- internals

    def _item_exists_anywhere(self, conn, item_id: str) -> bool:
        return (
            self._one(conn, "SELECT 1 FROM items WHERE item = ?", (item_id,))
            is not None
        )

    def _entity_exists(self, conn, entity: str) -> bool:
        return (
            self._one(
                conn,
                "SELECT 1 FROM entities WHERE entity = ? AND revoked_at IS NULL",
                (entity,),
            )
            is not None
        )

    def _fetch_events(self, conn, entity: str) -> list[dict]:
        return [
            _row_to_event(r)
            for r in conn.execute(
                "SELECT * FROM events WHERE entity = ? ORDER BY seq", (entity,)
            )
        ]

    def _fetch_batch_items(self, conn, entity: str) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for row in conn.execute(
            "SELECT ei.event_id, ei.item_id, ei.expected_version "
            "FROM event_items ei JOIN events e ON e.id = ei.event_id "
            "WHERE e.entity = ? ORDER BY e.seq",
            (entity,),
        ):
            out.setdefault(row["event_id"], []).append(
                {"item_id": row["item_id"], "expected_version": row["expected_version"]}
            )
        return out

    @staticmethod
    def _item_view(row: sqlite3.Row) -> dict:
        view = dict(row)
        view["version_token"] = rules.version_token(view)
        return view

    @staticmethod
    def _one(conn, sql: str, params) -> sqlite3.Row | None:
        return conn.execute(sql, params).fetchone()


def _mark_deduped(event: dict) -> dict:
    """Mark an event returned by an idempotent path as ``deduped``.

    The key is response-only: the stored row never carries it, so it cannot
    change the chain hash or a canonical encoding. It exists so a write that
    created nothing is never mistaken for a create.
    """
    event["deduped"] = True
    return event


def _row_to_event(row: sqlite3.Row) -> dict:
    return {
        "seq": row["seq"],
        "id": row["id"],
        "at": row["at"],
        "v": row["v"],
        "entity": row["entity"],
        "item": row["item"],
        "actor": row["actor"],
        "type": row["type"],
        "data": json.loads(row["data"]) if row["data"] else {},
        "source": row["source"],
        "idem": row["idem"],
        "prev": row["prev"],
        "hash": row["hash"],
        "approval": json.loads(row["approval"]) if row["approval"] else None,
    }


__all__ = ["LedgerStore", "LedgerError"]
