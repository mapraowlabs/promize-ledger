"""M2 Access: keys, roles and entity scoping.

The door never trusts the body. An event's ``entity`` and ``actor`` come from
the key resolved here; the caller cannot type either. A key binds to a
principal, an entity and a role. The principal outlives rotation, so
attribution survives it.

Three roles:

* ``writer``  — read and write inside its one entity;
* ``reader``  — read inside its one entity;
* ``coordinator`` — read across every entity, never write, and only through
  the non-sensitive projection (item id, label, owner, status, due).

Every read, every refused write and every authentication failure is written to
the append-only ``call_log``. Admin actions (grant, mint, rotate, revoke) are
written to the append-only ``admin_audit``. Secrets are shown once and stored
only as a scrypt hash; they never enter the database, a log or a response.

M8 adds two things on top of that model:

* a **shared scope**, `entity:all`, for cross-cutting fleet rules. Every fleet
  principal reads it; only writers whose entity name is listed in
  `[shared_scope] write_entities` may write it (empty by default, so no entity
  may write it until an operator lists names), so a key from any other entity
  can never put content into the shared entity. Its content must be
  entity-neutral, which is a **rule checked by inspection, not a filter this
  module can run**; the ledger stores what it is given.
* **read before acting**, enforced for ledger writes: with
  `[read_receipt] require_shared`, a write also needs a recent successful read
  of the shared entity. It proves a read call happened, not that the model
  applied it, and it reaches **ledger writes only**: a chat reply, a message, an
  email or a decision that never opens an item is outside what this layer can
  see, let alone gate.

This module is the layer the MCP door (M3) will translate. It is not the door.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets as _secrets
from dataclasses import dataclass

from . import ops, trial_report
from .canonical import canonical_json
from .cursor import decode as _decode_cursor, encode as _encode_cursor
from .db import connect as _connect
from .errors import (
    AccessDenied,
    AuthError,
    InvalidEvent,
    LedgerError,
    OwnerNotMember,
    ReadReceiptRequired,
)
from .ids import new_id, utc_after_iso, utcnow_iso
from .store import LedgerStore

SECRET_PREFIX = "pzk"
SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1

WRITER = "writer"
READER = "reader"
COORDINATOR = "coordinator"
ROLES = (WRITER, READER, COORDINATOR)

# Types the `transition` door operation may carry. `open`, `close` and
# `batch_verify` have their own calls; `item.opened`/`item.verified` here are
# refused.
TRANSITION_TYPES = (
    "item.owner_set",
    "item.blocked",
    "item.unblocked",
    "item.dropped",
)

# The only fields a coordinator may see, across entities.
PUBLIC_FIELDS = ("item", "label", "owner", "status", "due")

# M7 read receipt: the read tools whose success can authorise a write, and the
# write tools that need one. The receipt is one indexed lookup on
# `call_log_entity_at_idx` (entity, at); no new table and no migration.
#
# `list_items` counts as a receipt too: the phase-2 read (status filter,
# `scope=all`) shows the same entity content as `list_open`, so refusing it as a
# read while accepting `list_open`/`get` was an accident of M6 ordering, not a
# boundary. `whoami`, `verify_chain`, `list_entities` and the operator reads
# (`stats`, `backup_status`, `trial_report`) stay out: they show counts, not the
# entity's items, so they cannot stand in for reading the rules.
RECEIPT_READ_TOOLS = ("list_open", "list_items", "get")

# M8 shared scope. `scope` carries a read or a write to the neutral shared
# entity (`all` by default); its only allowed value is that name, and anything
# else fails closed. A shared read or write is logged against the shared entity,
# never the caller's own, so the receipt and the trial report can separate
# shared traffic.
SHARED_SCOPE_ARG = "scope"

DEFAULT_GRACE_SECONDS = 3600


@dataclass(frozen=True)
class KeyContext:
    key_id: str
    principal: str
    entity: str | None
    role: str


def _hash_secret(secret: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(
        secret.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32
    )
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${dk.hex()}"


def _verify_secret(secret: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_hex, dk_hex = stored.split("$")
        if algo != "scrypt":
            return False
        dk = hashlib.scrypt(
            secret.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(dk_hex) // 2,
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk.hex(), dk_hex)


class AccessLayer:
    def __init__(self, store: LedgerStore) -> None:
        self.store = store
        # Per-process cursor-signing key (M3 F9). Never the event or approval
        # key, and never persisted: a restart invalidates outstanding cursors.
        self._cursor_key = os.urandom(32)

    # ------------------------------------------------------------- plumbing

    def _connect(self):
        return self.store._connect()

    @staticmethod
    def _row(conn, sql, params):
        return conn.execute(sql, params).fetchone()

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

    def _log(
        self,
        *,
        caller,
        principal,
        entity,
        tool,
        purpose,
        routine_run,
        outcome,
        result_count=None,
        reason=None,
    ):
        with self.store.write_lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT INTO call_log"
                    "(call_id, at, caller, principal, entity, routine_run, tool, "
                    " purpose, outcome, result_count, reason) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        new_id("cal"),
                        utcnow_iso(),
                        caller,
                        principal,
                        entity,
                        routine_run,
                        tool,
                        purpose,
                        outcome,
                        result_count,
                        reason,
                    ),
                )
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    # ---------------------------------------------------------- bootstrap

    def create_entity(self, name, *, actor, policy=None):
        return self.store.create_entity(name, actor=actor, policy=policy)

    def create_principal(self, name, kind, *, actor):
        return self.store.create_principal(name, kind, actor=actor)

    def grant_role(self, principal, entity, role, *, actor):
        """Grant a principal a role in an entity (idempotent)."""
        if role not in ROLES:
            raise InvalidEvent(f"unknown role {role}")
        if role == COORDINATOR:
            if entity is not None:
                raise InvalidEvent("coordinator is a global role; entity must be None")
            # Global role, no membership row, but still audited.
            with self.store.write_lock:
                conn = self._connect()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    if self._row(
                        conn,
                        "SELECT 1 FROM principals WHERE principal = ? AND disabled_at IS NULL",
                        (principal,),
                    ) is None:
                        raise InvalidEvent(f"unknown principal {principal}")
                    self._audit(
                        conn,
                        actor,
                        "member.grant",
                        scope=None,
                        detail={"principal": principal, "role": role},
                    )
                    conn.execute("COMMIT")
                except Exception:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
                finally:
                    conn.close()
            return None
        if not entity:
            raise InvalidEvent("entity required for writer/reader roles")
        with self.store.write_lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                if self._row(
                    conn,
                    "SELECT 1 FROM entities WHERE entity = ? AND revoked_at IS NULL",
                    (entity,),
                ) is None:
                    raise InvalidEvent(f"unknown entity {entity}")
                if self._row(
                    conn,
                    "SELECT 1 FROM principals WHERE principal = ? AND disabled_at IS NULL",
                    (principal,),
                ) is None:
                    raise InvalidEvent(f"unknown principal {principal}")
                conn.execute(
                    "INSERT INTO entity_principals"
                    "(entity, principal, role, granted_at, granted_by, revoked_at) "
                    "VALUES (?, ?, ?, ?, ?, NULL) "
                    "ON CONFLICT(entity, principal, role) DO UPDATE SET "
                    " revoked_at = NULL, granted_at = excluded.granted_at, "
                    " granted_by = excluded.granted_by",
                    (entity, principal, role, utcnow_iso(), actor),
                )
                self._audit(
                    conn,
                    actor,
                    "member.grant",
                    scope=entity,
                    detail={"principal": principal, "role": role},
                )
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
        return None

    # ------------------------------------------------------------- keys

    @staticmethod
    def _new_secret(key_id: str) -> str:
        return f"{SECRET_PREFIX}.{key_id}.{_secrets.token_urlsafe(32)}"

    def mint_key(self, principal, entity, role, *, actor, ttl_seconds=None):
        """Mint a key. Returns ``(key_id, secret)``; the secret is shown once."""
        if role not in ROLES:
            raise InvalidEvent(f"unknown role {role}")
        if role == COORDINATOR:
            if entity is not None:
                raise InvalidEvent("coordinator is a global role; entity must be None")
        else:
            if not entity:
                raise InvalidEvent("entity required for writer/reader roles")

        key_id = new_id("key")
        secret = self._new_secret(key_id)
        expires_at = utc_after_iso(ttl_seconds) if ttl_seconds is not None else None

        with self.store.write_lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                if self._row(
                    conn,
                    "SELECT 1 FROM principals WHERE principal = ? AND disabled_at IS NULL",
                    (principal,),
                ) is None:
                    raise InvalidEvent(f"unknown principal {principal}")
                if role != COORDINATOR:
                    if self._row(
                        conn,
                        "SELECT 1 FROM entities WHERE entity = ? AND revoked_at IS NULL",
                        (entity,),
                    ) is None:
                        raise InvalidEvent(f"unknown entity {entity}")
                    member = self._row(
                        conn,
                        "SELECT 1 FROM entity_principals WHERE entity = ? AND principal = ? "
                        "AND role = ? AND revoked_at IS NULL",
                        (entity, principal, role),
                    )
                    if member is None:
                        raise InvalidEvent(
                            f"principal {principal} is not a {role} of {entity}"
                        )
                conn.execute(
                    "INSERT INTO keys"
                    "(key_id, principal, entity, role, secret_hash, created_at, "
                    " created_by, expires_at, revoked_at, grace_until) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)",
                    (
                        key_id,
                        principal,
                        entity,
                        role,
                        _hash_secret(secret),
                        utcnow_iso(),
                        actor,
                        expires_at,
                    ),
                )
                self._audit(
                    conn,
                    actor,
                    "key.mint",
                    scope=entity,
                    key_id=key_id,
                    detail={"principal": principal, "role": role},
                )
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
        return key_id, secret

    def rotate_key(
        self,
        key_id,
        *,
        actor,
        grace_seconds=DEFAULT_GRACE_SECONDS,
        ttl_seconds=None,
    ):
        """Mint a key for the same principal, entity and role; grace the old one.

        The old key works until ``grace_until`` and is refused after it. A
        revoke (not a rotate) is refused immediately.
        """
        new_key = new_id("key")
        secret = self._new_secret(new_key)
        with self.store.write_lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                old = self._row(conn, "SELECT * FROM keys WHERE key_id = ?", (key_id,))
                if old is None:
                    raise AuthError("unknown key")
                # F7: a revoked or expired key cannot be rotated back to life.
                if old["revoked_at"] is not None:
                    raise AuthError("key revoked")
                if old["expires_at"] is not None and old["expires_at"] <= utcnow_iso():
                    raise AuthError("key expired")
                expires_at = (
                    utc_after_iso(ttl_seconds)
                    if ttl_seconds is not None
                    else old["expires_at"]
                )
                conn.execute(
                    "INSERT INTO keys"
                    "(key_id, principal, entity, role, secret_hash, created_at, "
                    " created_by, expires_at, revoked_at, grace_until) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)",
                    (
                        new_key,
                        old["principal"],
                        old["entity"],
                        old["role"],
                        _hash_secret(secret),
                        utcnow_iso(),
                        actor,
                        expires_at,
                    ),
                )
                conn.execute(
                    "UPDATE keys SET grace_until = ? WHERE key_id = ?",
                    (utc_after_iso(grace_seconds), key_id),
                )
                self._audit(
                    conn,
                    actor,
                    "key.rotate",
                    scope=old["entity"],
                    key_id=key_id,
                    detail={"new_key_id": new_key},
                )
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
        return new_key, secret

    def revoke_key(self, key_id, *, actor, reason=None):
        """Revoke a key at once, whatever grace it had."""
        with self.store.write_lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = self._row(conn, "SELECT * FROM keys WHERE key_id = ?", (key_id,))
                if row is None:
                    raise AuthError("unknown key")
                conn.execute(
                    "UPDATE keys SET revoked_at = ? WHERE key_id = ?",
                    (utcnow_iso(), key_id),
                )
                self._audit(
                    conn,
                    actor,
                    "key.revoke",
                    scope=row["entity"],
                    key_id=key_id,
                    detail={"reason": reason} if reason else None,
                )
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
        return None

    def list_keys(self, principal=None) -> list[dict]:
        """Key metadata only. Never returns the secret or its hash."""
        sql = (
            "SELECT key_id, principal, entity, role, created_at, expires_at, "
            "revoked_at, grace_until FROM keys"
        )
        params: tuple = ()
        if principal is not None:
            sql += " WHERE principal = ?"
            params = (principal,)
        sql += " ORDER BY created_at"
        conn = self._connect()
        try:
            return [dict(r) for r in conn.execute(sql, params)]
        finally:
            conn.close()

    # ------------------------------------------------------- authentication

    def authenticate(self, secret, *, purpose=None, routine_run=None) -> KeyContext:
        key_id = None
        try:
            key_id = self._secret_key_id(secret)
            conn = self._connect()
            try:
                row = self._row(conn, "SELECT * FROM keys WHERE key_id = ?", (key_id,))
                principal = (
                    self._row(
                        conn,
                        "SELECT disabled_at FROM principals WHERE principal = ?",
                        (row["principal"],),
                    )
                    if row is not None
                    else None
                )
            finally:
                conn.close()

            if row is None:
                raise AuthError("unknown key")
            if not _verify_secret(secret, row["secret_hash"]):
                raise AuthError("bad key")
            if row["revoked_at"] is not None:
                raise AuthError("key revoked")
            now = utcnow_iso()
            if row["expires_at"] is not None and row["expires_at"] <= now:
                raise AuthError("key expired")
            if row["grace_until"] is not None and row["grace_until"] <= now:
                raise AuthError("key past its rotation grace window")
            if principal is None or principal["disabled_at"] is not None:
                raise AuthError("principal disabled")
            return KeyContext(
                key_id=key_id,
                principal=row["principal"],
                entity=row["entity"],
                role=row["role"],
            )
        except AuthError as exc:
            self._log(
                # F6: a key id is not trusted before the secret verifies, so a
                # forged secret cannot pollute the call log with a victim's id.
                caller=None,
                principal=None,
                entity=None,
                tool="authenticate",
                purpose=purpose,
                routine_run=routine_run,
                outcome="refused",
                result_count=0,
                reason=str(exc),
            )
            exc.logged_by_access = True
            raise

    @staticmethod
    def _secret_key_id(secret) -> str:
        if not isinstance(secret, str):
            raise AuthError("bad key")
        parts = secret.split(".")
        if len(parts) != 3 or parts[0] != SECRET_PREFIX or not parts[1]:
            raise AuthError("bad key")
        return parts[1]

    # -------------------------------------------------------------- reads

    def whoami(self, ctx: KeyContext) -> dict:
        return {
            "key_id": ctx.key_id,
            "principal": ctx.principal,
            "entity": ctx.entity,
            "role": ctx.role,
        }

    def _cap(self, limit):
        cap = self.store.config.max_items_per_read
        if limit is None:
            return cap
        value = int(limit)
        if value < 0:
            raise InvalidEvent("limit must be zero or greater")
        return min(value, cap)

    # -- shared scope (M8) -------------------------------------------------

    def _shared_name(self) -> str:
        return str(self.store.config.shared_scope_name)

    def _shared_read_entity(self, ctx, scope):
        """Resolve a read's target entity and the entity to log it against.

        ``scope=None`` is the M7 behaviour: the coordinator reads across
        entities (entity ``None``), a writer/reader reads its own. Only the
        shared scope name is a valid ``scope``; anything else raises a typed
        ``InvalidEvent`` so the door refuses it and logs it, never a traceback.
        """
        if scope is None:
            entity = None if ctx.role == COORDINATOR else ctx.entity
            return entity, ctx.entity
        shared = self._shared_name()
        if scope != shared:
            raise InvalidEvent(
                f"scope must be '{shared}' or omitted; refusing '{scope}'"
            )
        # Every fleet principal (writers, readers, the coordinator) may read it.
        return shared, shared

    def _entity_name(self, entity_id):
        """The business name of a live entity id, or ``None`` if there is none.

        Keys, events and the call log carry the entity **id**; the config lists
        **names** (as a fleet manifest names them), so the shared-write boundary
        resolves the one to the other with one indexed primary-key read.

        ``None`` for an unknown or revoked id is deliberate (verification
        F-M8-2): returning the id would let an id that literally equals a
        configured name pass the boundary, so the caller must treat ``None`` as a
        refusal, and no configured name can ever be ``None``.
        """
        if entity_id is None:
            return None
        conn = self._connect()
        try:
            row = self._row(
                conn,
                "SELECT name FROM entities WHERE entity = ? AND revoked_at IS NULL",
                (entity_id,),
            )
        finally:
            conn.close()
        return row["name"] if row else None

    def _shared_write_entity(self, ctx, scope) -> str:
        """Resolve a write's target entity, enforcing the M8 boundary.

        A shared write is allowed only for a writer whose own entity **name** is
        listed in ``[shared_scope] write_entities`` (empty by default, so no
        entity may write the shared scope until an operator lists names). A
        writer of any other entity is refused with ``AccessDenied``, so no
        content of theirs can enter the shared entity through their keys.

        The shared entity's id is the scope name itself (the fleet provisioner
        creates it that way), so its items, its chain, the ``call_log`` rows and
        the ``scope`` argument all say the same string.
        """
        if scope is None:
            return ctx.entity
        shared = self._shared_name()
        if scope != shared:
            raise InvalidEvent(
                f"scope must be '{shared}' or omitted; refusing '{scope}'"
            )
        allowed = tuple(self.store.config.shared_scope_write_entities)
        name = self._entity_name(ctx.entity)
        if name is None:
            raise AccessDenied(
                f"unknown or revoked entity id {ctx.entity!r} may not write the "
                f"shared scope '{shared}'"
            )
        if name not in allowed:
            raise AccessDenied(
                f"entity {name} may not write the shared scope '{shared}'; "
                f"only writers of {', '.join(allowed) or '(none configured)'} may"
            )
        return shared

    def list_open(
        self, ctx, *, purpose=None, routine_run=None, limit=None, scope=None
    ) -> list[dict]:
        entity, log_entity = self._shared_read_entity(ctx, scope)
        if ctx.role == COORDINATOR:
            rows = self.store.list_items(
                entity, status="open", limit=self._cap(limit)
            )
            result = [{k: r.get(k) for k in PUBLIC_FIELDS} for r in rows]
        else:
            result = self.store.list_items(entity, status="open", limit=self._cap(limit))
        self._log_ok(ctx, "list_open", purpose, routine_run, len(result), entity=log_entity)
        return result

    def get(self, ctx, item_id, *, purpose=None, routine_run=None, scope=None):
        entity, log_entity = self._shared_read_entity(ctx, scope)
        if ctx.role == COORDINATOR:
            item = self.store.get_item(item_id) if entity is None else self.store.get_item_in(
                entity, item_id
            )
        else:
            item = self.store.get_item_in(entity, item_id)
        if item is None or (entity is not None and item["entity"] != entity):
            self._log_ok(ctx, "get", purpose, routine_run, 0, entity=log_entity)
            return None
        result = (
            {k: item.get(k) for k in PUBLIC_FIELDS}
            if ctx.role == COORDINATOR
            else item
        )
        self._log_ok(ctx, "get", purpose, routine_run, 1, entity=log_entity)
        return result

    def list_open_page(
        self,
        ctx,
        *,
        cursor=None,
        limit=None,
        purpose=None,
        routine_run=None,
        scope=None,
    ) -> dict:
        """Paged `list_open` for the door. Returns items plus a next cursor.

        With ``scope=all`` the shared entity is listed and the call is logged
        against it; the coordinator's cross-entity view is unchanged when no
        scope is given.
        """
        entity, log_entity = self._shared_read_entity(ctx, scope)
        query = f"list_open:{entity or '*'}:{ctx.role}"
        try:
            after = _decode_cursor(cursor, self._cursor_key, query=query).get("item")
        except LedgerError as exc:
            self._log_refused(ctx, "list_open", purpose, routine_run, exc, entity=log_entity)
            exc.logged_by_access = True
            raise
        cap = self._cap(limit)
        rows = self.store.list_items_page(
            entity=entity,
            status="open",
            after=after,
            limit=cap + 1,
        )
        has_more = len(rows) > cap
        page = rows[:cap]
        if ctx.role == COORDINATOR:
            items = [{k: r.get(k) for k in PUBLIC_FIELDS} for r in page]
        else:
            items = page
        next_cursor = (
            _encode_cursor({"item": page[-1]["item"]}, self._cursor_key, query=query)
            if has_more and page
            else None
        )
        self._log_ok(
            ctx, "list_open", purpose, routine_run, len(items), entity=log_entity
        )
        return {"items": items, "next_cursor": next_cursor}

    def get_page(
        self,
        ctx,
        item_id,
        *,
        cursor=None,
        limit=None,
        purpose=None,
        routine_run=None,
        scope=None,
    ) -> dict:
        """Item view plus a cursor-paged slice of its event history.

        The coordinator gets only the non-sensitive item view and no history,
        because events carry `title` and `data`. With ``scope=all`` the item is
        looked up and its history read in the shared entity, and the call is
        logged against it.
        """
        entity, log_entity = self._shared_read_entity(ctx, scope)
        if ctx.role == COORDINATOR and entity is None:
            item = self.store.get_item(item_id)
        else:
            item = self.store.get_item_in(entity, item_id)
        if item is None or (entity is not None and item["entity"] != entity):
            self._log_ok(ctx, "get", purpose, routine_run, 0, entity=log_entity)
            return {"item": None, "events": [], "next_cursor": None}
        if ctx.role == COORDINATOR:
            self._log_ok(ctx, "get", purpose, routine_run, 1, entity=log_entity)
            return {
                "item": {k: item.get(k) for k in PUBLIC_FIELDS},
                "events": [],
                "next_cursor": None,
            }

        cap = self.store.config.max_events_per_read
        if limit is not None:
            value = int(limit)
            if value < 0:
                raise InvalidEvent("limit must be zero or greater")
            cap = min(value, cap)
        query = f"get:{entity or '*'}:{ctx.role}:{item_id}"
        try:
            after = int(
                _decode_cursor(cursor, self._cursor_key, query=query).get("seq") or 0
            )
        except LedgerError as exc:
            self._log_refused(ctx, "get", purpose, routine_run, exc, entity=log_entity)
            exc.logged_by_access = True
            raise
        rows = self.store.list_events(
            entity=entity, item=item_id, after_seq=after, limit=cap + 1
        )
        has_more = len(rows) > cap
        page = rows[:cap]
        next_cursor = (
            _encode_cursor({"seq": page[-1]["seq"]}, self._cursor_key, query=query)
            if has_more and page
            else None
        )
        self._log_ok(ctx, "get", purpose, routine_run, 1, entity=log_entity)
        return {"item": item, "events": page, "next_cursor": next_cursor}

    def verify_chain(self, ctx, entity=None, *, purpose=None, routine_run=None) -> dict:
        target = entity if ctx.role == COORDINATOR else ctx.entity
        report = self.store.verify_chain(target)
        self._log_ok(ctx, "verify_chain", purpose, routine_run, report.get("checked", 0))
        return report

    def stats(self, ctx, *, since=None, bucket="hour", purpose=None, routine_run=None) -> dict:
        """Coordinator-only aggregate counts over the call log. Read-only.

        A writer or reader key is refused with a typed ``AccessDenied`` and the
        refusal is logged as usual; it is never a silently empty result. The
        aggregate is computed first and the ``stats`` call is logged after, so
        the current call is not inside its own response while later calls count
        it as a read.
        """
        try:
            if ctx.role != COORDINATOR:
                raise AccessDenied(f"role {ctx.role} may not read stats")
            result = self.store.call_log_stats(since=since, bucket=bucket)
        except LedgerError as exc:
            self._log_refused(ctx, "stats", purpose, routine_run, exc)
            exc.logged_by_access = True
            raise
        self._log_ok(ctx, "stats", purpose, routine_run, len(result["buckets"]))
        return result

    # --------------------------------------- viewer read-model (read-only)
    #
    # The web viewer needs a few more reads than M3 shipped. Every one of them
    # reuses M1/M2 code, enforces scope exactly like ``list_open``/``get`` (own
    # entity, the coordinator's non-sensitive roll-up, the shared entity for
    # anyone, deny by default) and writes only a ``call_log`` row. None opens a
    # write path, verifies an approval token or touches the schema.

    #: The closed status filter of ``list_items``; ``all`` maps to no filter.
    STATUS_FILTERS = {"open": "open", "closed": "closed", "all": None}

    def list_items_page(
        self,
        ctx,
        *,
        status="open",
        cursor=None,
        limit=None,
        purpose=None,
        routine_run=None,
        scope=None,
    ) -> dict:
        """Paged item listing with a status filter (open, closed or all).

        The filter is closed: anything but those three words is a typed refusal
        and is logged, never a silently empty page. Scope is the M8 read rule:
        a reader/writer lists its own entity, the coordinator lists the
        non-sensitive view across entities, and ``scope=<shared>`` lists the
        shared entity for any principal.
        """
        entity, log_entity = self._shared_read_entity(ctx, scope)
        if status is None:
            status = "open"
        if status not in self.STATUS_FILTERS:
            exc = InvalidEvent(
                "status must be one of "
                f"{', '.join(self.STATUS_FILTERS)}; refusing {status!r}"
            )
            self._log_refused(ctx, "list_items", purpose, routine_run, exc, entity=log_entity)
            exc.logged_by_access = True
            raise exc
        query = f"list_items:{status}:{entity or '*'}:{ctx.role}"
        try:
            after = _decode_cursor(cursor, self._cursor_key, query=query).get("item")
        except LedgerError as exc:
            self._log_refused(ctx, "list_items", purpose, routine_run, exc, entity=log_entity)
            exc.logged_by_access = True
            raise
        cap = self._cap(limit)
        rows = self.store.list_items_page(
            entity=entity,
            status=self.STATUS_FILTERS[status],
            after=after,
            limit=cap + 1,
        )
        has_more = len(rows) > cap
        page = rows[:cap]
        if ctx.role == COORDINATOR:
            items = [{k: r.get(k) for k in PUBLIC_FIELDS} for r in page]
        else:
            items = page
        next_cursor = (
            _encode_cursor({"item": page[-1]["item"]}, self._cursor_key, query=query)
            if has_more and page
            else None
        )
        self._log_ok(
            ctx, "list_items", purpose, routine_run, len(items), entity=log_entity
        )
        return {"items": items, "next_cursor": next_cursor}

    def list_entities(
        self, ctx, *, purpose=None, routine_run=None, scope=None
    ) -> dict:
        """Entities and their item counts (open, closed, total).

        No scope: a reader/writer sees only its own entity, the coordinator the
        live-entity roll-up. ``scope=<shared>`` sees the shared entity for any
        principal. A reader never learns another entity's presence or counts.
        """
        entity, log_entity = self._shared_read_entity(ctx, scope)
        counts = self.store.item_counts_by_entity()
        names = {
            row["entity"]: row["name"]
            for row in self.store.list_entities_detail()
            if row["revoked_at"] is None
        }
        if entity is None:
            live = [e for e in self.store.list_entities() if e in names]
            entries = [self._entity_entry(e, names.get(e), counts.get(e)) for e in live]
        else:
            entries = [self._entity_entry(entity, names.get(entity), counts.get(entity))]
        self._log_ok(
            ctx, "list_entities", purpose, routine_run, len(entries), entity=log_entity
        )
        return {"entities": entries}

    @staticmethod
    def _entity_entry(entity, name, count) -> dict:
        count = count or {}
        return {
            "entity": entity,
            "name": name,
            "counts": {
                "open": int(count.get("open", 0)),
                "closed": int(count.get("closed", 0)),
                "total": int(count.get("total", 0)),
            },
        }

    def approvals(self, ctx, *, limit=None, purpose=None, routine_run=None, scope=None) -> dict:
        """Read-only approvals: the pending queue and the consumed history.

        The queue is every gated ``authorised`` event with no outcome yet; the
        history is the append-only ``approval_nonces`` rows. No approval token
        is read or verified. A reader/writer sees its own entity, the
        coordinator sees a roll-up without approver names or action payloads,
        and ``scope=<shared>`` sees the shared entity for any principal.
        """
        entity, log_entity = self._shared_read_entity(ctx, scope)
        cap = self._cap(limit)
        pending = self.store.pending_approvals(entity)
        history = self.store.approval_history(entity)
        rollup = ctx.role == COORDINATOR and entity is None
        if rollup:
            queue = [self._public_approval(e) for e in pending[:cap]]
            hist = [self._public_approval_history(row) for row in history[:cap]]
        else:
            queue = [self._approval_entry(e) for e in pending[:cap]]
            hist = [self._approval_history_entry(row) for row in history[:cap]]
        self._log_ok(ctx, "approvals", purpose, routine_run, len(queue), entity=log_entity)
        return {
            "queue": queue,
            "history": hist,
            "queue_count": len(pending),
            "history_count": len(history),
        }

    @staticmethod
    def _approval_entry(event) -> dict:
        approval = event.get("approval") or {}
        return {
            "event_id": event["id"],
            "item": event["item"],
            "type": event["type"],
            "entity": event["entity"],
            "approver": approval.get("approver"),
            "authorised_at": event["at"],
            "expires_at": approval.get("expires_at"),
            "action": event.get("data", {}).get("action"),
        }

    @staticmethod
    def _public_approval(event) -> dict:
        return {
            "event_id": event["id"],
            "item": event["item"],
            "type": event["type"],
            "authorised_at": event["at"],
        }

    @staticmethod
    def _approval_history_entry(row) -> dict:
        return {
            "event_id": row["event_id"],
            "item": row["item"],
            "type": row["type"],
            "entity": row["entity"],
            "approver": row["approver"],
            "consumed_at": row["consumed_at"],
        }

    @staticmethod
    def _public_approval_history(row) -> dict:
        return {
            "event_id": row["event_id"],
            "item": row["item"],
            "type": row["type"],
            "consumed_at": row["consumed_at"],
        }

    def backup_status(self, ctx, *, purpose=None, routine_run=None) -> dict:
        """Coordinator-only: the latest backup's time, size and chain head.

        A reader/writer key is refused with a typed ``AccessDenied``; the file
        is read read-only and the live ledger is compared read-only. No backup
        is taken and nothing is written.
        """
        try:
            if ctx.role != COORDINATOR:
                raise AccessDenied(f"role {ctx.role} may not read backup status")
            config = self.store.config
            backup_dir = config.backup_dir
            latest = ops.latest_backup(backup_dir) if backup_dir else None
            if latest is None:
                result = {
                    "ok": False,
                    "backup": None,
                    "chain": None,
                    "verified": None,
                    "reason": f"no backup found under {backup_dir}",
                }
            else:
                result = ops.backup_status(latest, config.db_path)
        except LedgerError as exc:
            self._log_refused(ctx, "backup_status", purpose, routine_run, exc)
            exc.logged_by_access = True
            raise
        self._log_ok(ctx, "backup_status", purpose, routine_run, 1)
        return result

    def trial_report(self, ctx, *, purpose=None, routine_run=None) -> dict:
        """Coordinator-only: the M7 fleet trial report, read-only.

        Reuses ``trial_report.build`` exactly as the ops CLI does: the database
        is opened ``mode=ro``, no store, no migration, no writer lock, nothing
        written. A reader/writer key is refused with a typed ``AccessDenied``.
        """
        try:
            if ctx.role != COORDINATOR:
                raise AccessDenied(f"role {ctx.role} may not read the trial report")
            result = trial_report.build(self.store.db_path, config=self.store.config)
        except LedgerError as exc:
            self._log_refused(ctx, "trial_report", purpose, routine_run, exc)
            exc.logged_by_access = True
            raise
        self._log_ok(ctx, "trial_report", purpose, routine_run, 1)
        return result

    # --------------------------------------------------------------- admin

    def _admin_ids(self) -> frozenset[str]:
        """The primary ids the global ``[admin] principals`` list resolves to.

        Every entry is resolved, not just the first match, so an ambiguous or
        stale entry fails the gate closed for every caller instead of being
        masked by an earlier match.
        """
        return frozenset(
            self.store.resolve_admin_ref(str(ref))
            for ref in self.store.config.admin_principals
        )

    def _is_admin(self, ctx: KeyContext, entity_ref: str | None) -> bool:
        """True when the principal may rename ``entity_ref``.

        v1 grants admin globally through ``[admin] principals`` in the config,
        keyed to the principal **id**; a legacy name entry is tolerated only
        when it resolves to exactly one live principal. The per-entity
        ``entities.policy.admins`` list is honoured the same way, but no command
        sets it yet, so it is ungrantable in v1 (a known gap). Deny by default:
        anything not listed is refused, and an entry that does not resolve to
        exactly one principal raises ``AmbiguousAdminRef`` (a typed
        ``AccessDenied``) rather than widening or silently disabling the gate.
        """
        if ctx.principal in self._admin_ids():
            return True
        if not entity_ref:
            return False
        policy = self.store.entity_policy(entity_ref)
        admins = policy.get("admins") if isinstance(policy, dict) else None
        if not isinstance(admins, list):
            return False
        resolved = {self.store.resolve_admin_ref(str(ref)) for ref in admins}
        return ctx.principal in resolved

    def rename_entity(
        self, ctx: KeyContext, entity, name, *, purpose=None, routine_run=None
    ) -> dict:
        """Admin-only: rename a live entity's display name; metadata only.

        Exactly the CLI operation: only ``entities.name`` changes, and a real
        change writes one ``entity.rename`` ``admin_audit`` row with the
        principal as actor. No key or token is minted, no item or chain write is
        made and no scope is widened; a name equal to the current one is an
        idempotent no-op (no row, no audit). Deny by default: a principal
        without the admin capability is refused with a typed ``AccessDenied``
        and the refusal is logged, like ``backup_status``/``trial_report``.

        A refusal is attributed to the **target** entity, the way ``_write``
        attributes a refused write, not to the caller's entity; an unknown
        target keeps the raw reference (there is no id to name).
        """
        target = self.store.resolve_entity_ref(entity)
        log_entity = target if target is not None else entity
        try:
            if not self._is_admin(ctx, target):
                raise AccessDenied(
                    f"principal {ctx.principal} does not hold the admin "
                    f"capability for entity {entity!r}"
                )
            result = self.store.rename_entity(entity, name, actor=ctx.principal)
        except LedgerError as exc:
            self._log_refused(
                ctx, "rename_entity", purpose, routine_run, exc, entity=log_entity
            )
            exc.logged_by_access = True
            raise
        self._log_ok(
            ctx, "rename_entity", purpose, routine_run, 1, entity=log_entity
        )
        return result

    # -------------------------------------------------------------- writes

    def open_item(
        self,
        ctx,
        data,
        *,
        source=None,
        idem=None,
        purpose=None,
        routine_run=None,
        scope=None,
    ):
        def do(entity):
            # Owner policy: the owner must be a member of the item's entity. A
            # non-object body is the store's (or door's) shape error, so skip
            # here and let it refuse as a typed error.
            if isinstance(data, dict):
                self._require_owner_member(entity, data.get("owner"))
            return self.store.append_event(
                entity=entity,
                actor=ctx.principal,
                type="item.opened",
                data=data,
                source=source,
                idem=idem,
            )

        return self._write(ctx, "open", purpose, routine_run, do, scope=scope)

    def transition(
        self,
        ctx,
        item_id,
        type,  # noqa: A002 - the door field name
        data,
        expected_version,
        *,
        purpose=None,
        routine_run=None,
        scope=None,
    ):
        def do(entity):
            if type not in TRANSITION_TYPES:
                raise InvalidEvent(f"{type} is not a transition type")
            if type == "item.owner_set" and isinstance(data, dict):
                # Same owner policy as `open`: the new owner must be a member.
                # A missing owner stays the store validator's shape error.
                self._require_owner_member(entity, data.get("owner"))
            return self.store.append_event(
                entity=entity,
                actor=ctx.principal,
                type=type,
                item=item_id,
                data=data,
                expected_version=expected_version,
            )

        return self._write(
            ctx, "transition", purpose, routine_run, do, scope=scope
        )

    def close(
        self,
        ctx,
        item_id,
        expected_version,
        *,
        reason=None,
        purpose=None,
        routine_run=None,
        scope=None,
    ):
        data = {"reason": reason} if reason is not None else {}
        return self._write(
            ctx,
            "close",
            purpose,
            routine_run,
            lambda entity: self.store.append_event(
                entity=entity,
                actor=ctx.principal,
                type="item.closed",
                item=item_id,
                data=data,
                expected_version=expected_version,
            ),
            scope=scope,
        )

    def batch_verify(
        self,
        ctx,
        items,
        *,
        reason=None,
        at=None,
        purpose=None,
        routine_run=None,
        scope=None,
    ):
        data = {}
        if reason is not None:
            data["reason"] = reason
        if at is not None:
            data["at"] = at
        return self._write(
            ctx,
            "batch_verify",
            purpose,
            routine_run,
            lambda entity: self.store.append_event(
                entity=entity,
                actor=ctx.principal,
                type="item.verified",
                data=data,
                batch_items=items,
            ),
            scope=scope,
        )

    def record_authorised(
        self,
        ctx,
        item,
        type,  # noqa: A002 - the door field name
        action,
        approval_token,
        expected_version,
        *,
        external_ref=None,
        purpose=None,
        routine_run=None,
        scope=None,
    ):
        """Record a gated `authorised` event after verifying its token."""

        def do(entity):
            data = {"action": action if isinstance(action, dict) else {}}
            if external_ref is not None:
                data["external_ref"] = external_ref
            return self.store.append_event(
                entity=entity,
                actor=ctx.principal,
                type=type,
                item=item,
                data=data,
                approval_token=approval_token,
                expected_version=expected_version,
            )

        return self._write(
            ctx, "transition", purpose, routine_run, do, scope=scope
        )

    def record_outcome(
        self,
        ctx,
        item,
        type,  # noqa: A002
        authorised_event_id,
        external_ref,
        expected_version,
        *,
        purpose=None,
        routine_run=None,
        scope=None,
    ):
        """Record a gated `executed`/`failed` event. No token; it is an outcome."""

        def do(entity):
            return self.store.append_event(
                entity=entity,
                actor=ctx.principal,
                type=type,
                item=item,
                data={
                    "authorised_event_id": authorised_event_id,
                    "external_ref": external_ref,
                },
                expected_version=expected_version,
            )

        return self._write(
            ctx, "transition", purpose, routine_run, do, scope=scope
        )

    def _write(self, ctx, tool, purpose, routine_run, fn, *, scope=None):
        """Run one writer write behind the policy gates, then log it.

        Order matters and is the product here: role, then the shared-scope
        boundary, then the read receipt(s), then the store write. Every gate
        raises before ``fn`` runs, so a refusal can never half-write, and the
        ``call_log`` row is attributed to the *target* entity (``all`` for a
        shared write), which is what the receipt and the trial report read.
        """
        target = ctx.entity
        log_entity = ctx.entity
        shared = self._shared_name() if scope is not None else None
        if shared is not None and scope == shared:
            # A shared attempt is attributed to the shared entity before the role
            # gate (verification F-M8-3), so a reader's or the coordinator's
            # refusal is logged against `all` like a writer's, not against its
            # own entity. A bogus scope is not a shared attempt: it stays
            # attributed to the caller and is refused as a bad request.
            log_entity = shared
        try:
            self._require_writer(ctx)
            if scope is not None:
                target = self._shared_write_entity(ctx, scope)
            self._require_read_receipt(ctx, target)
            result = fn(target)
        except LedgerError as exc:
            self._log_refused(
                ctx, tool, purpose, routine_run, exc, entity=log_entity
            )
            exc.logged_by_access = True
            raise
        self._log_ok(ctx, tool, purpose, routine_run, 1, entity=log_entity)
        return result

    # -------------------------------------------------------- owner policy

    def _resolve_principal(self, ref):
        """A live principal id for ``ref``: an exact id, or a unique name.

        A name matches case-insensitively, because owners are written as display
        names (for instance with a capital letter) while a provisioned
        principal's name is the manifest's spelling; the case is cosmetic and
        must not decide ownership. The id match stays exact.
        """
        conn = self._connect()
        try:
            row = self._row(
                conn,
                "SELECT principal FROM principals "
                "WHERE principal = ? AND disabled_at IS NULL",
                (ref,),
            )
            if row is not None:
                return row["principal"]
            rows = conn.execute(
                "SELECT principal FROM principals "
                "WHERE lower(name) = lower(?) AND disabled_at IS NULL",
                (ref,),
            ).fetchall()
        finally:
            conn.close()
        return rows[0]["principal"] if len(rows) == 1 else None

    def _is_entity_member(self, entity, principal) -> bool:
        conn = self._connect()
        try:
            row = self._row(
                conn,
                "SELECT 1 FROM entity_principals "
                "WHERE entity = ? AND principal = ? AND revoked_at IS NULL LIMIT 1",
                (entity, principal),
            )
        finally:
            conn.close()
        return row is not None

    def _require_owner_member(self, entity, owner) -> None:
        """Owner policy: an item's owner must be a member of its entity.

        ``owner`` is resolved to a live principal (by id, or by a unique display
        name); an unknown or ambiguous reference, or a principal with no live
        writer or reader role in ``entity``, is refused with ``OwnerNotMember``.
        The caller is already a writer of the entity, so any writer may reassign
        to another member. A policy gate: it runs before the store write and
        writes nothing itself, so a refusal cannot half-write.
        """
        if not isinstance(owner, str) or not owner.strip():
            # The shape is the store validator's job; nothing to resolve here.
            return
        principal = self._resolve_principal(owner.strip())
        if principal is None:
            raise OwnerNotMember(
                f"owner {owner!r} does not resolve to exactly one live principal"
            )
        if not self._is_entity_member(entity, principal):
            raise OwnerNotMember(
                f"owner {owner!r} is not a member of entity {entity!r}; "
                "only writers and readers of the entity may own its items"
            )

    @staticmethod
    def _require_writer(ctx: KeyContext) -> None:
        if ctx.role != WRITER:
            raise AccessDenied(f"role {ctx.role} may not write")

    def _has_ok_read_receipt(self, ctx: KeyContext, entity, cutoff: str) -> bool:
        placeholders = ", ".join("?" for _ in RECEIPT_READ_TOOLS)
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT 1 FROM call_log WHERE principal = ? AND entity = ? "
                "AND outcome = 'ok' "
                f"AND tool IN ({placeholders}) AND at >= ? LIMIT 1",
                (ctx.principal, entity, *RECEIPT_READ_TOOLS, cutoff),
            ).fetchone()
        finally:
            conn.close()
        return row is not None

    def _require_read_receipt(self, ctx: KeyContext, target=None) -> None:
        """Refuse a writer's write without the recent successful reads it needs.

        M7 rule: a ``call_log`` row with the same principal, the **target**
        entity, ``outcome = 'ok'``, a read tool and ``at`` inside the window. A
        read in another entity never authorises a write, because the entity is
        in the query.

        M8 rule (``[read_receipt] require_shared``, on by default): a write also
        needs a recent successful shared read (``entity = all``) by the same
        principal. For a write in the caller's own entity that is one read of
        each; for a write in ``all`` both reduce to the single shared read.

        This is a policy gate: it runs before the store write and never writes
        anything itself, so it cannot half-write. Honest limit, kept in the
        code deliberately: a receipt proves a read call happened, not that the
        model applied what it read.
        """
        config = self.store.config
        if not config.read_receipt_enabled:
            return
        window = int(config.read_receipt_window_seconds)
        cutoff = utc_after_iso(-window)
        target = ctx.entity if target is None else target
        shared = self._shared_name()

        reads = ", ".join(RECEIPT_READ_TOOLS)

        def own_refusal() -> ReadReceiptRequired:
            return ReadReceiptRequired(
                f"no successful read by this principal in entity {target} "
                f"in the last {window}s (one of: {reads}); read first, then write"
            )

        def shared_refusal() -> ReadReceiptRequired:
            return ReadReceiptRequired(
                f"no successful shared read by this principal in the last "
                f"{window}s (one of: {reads} with scope='{shared}'); "
                f"read the shared rules first, then write"
            )

        if target == shared:
            # A write in the shared entity: the M7 same-entity read and the M8
            # shared read are the same read, so one `all` read satisfies both.
            # It stays required when `require_shared` is off, because M7 is
            # universal: a writer must have read the entity it writes in. Only
            # the message differs, so the M8 wording is used when M8 is on.
            if self._has_ok_read_receipt(ctx, shared, cutoff):
                return
            raise shared_refusal() if config.read_receipt_require_shared else own_refusal()

        if not self._has_ok_read_receipt(ctx, target, cutoff):
            raise own_refusal()
        if not config.read_receipt_require_shared:
            return
        if not self._has_ok_read_receipt(ctx, shared, cutoff):
            raise shared_refusal()

    def record_refusal(
        self,
        *,
        tool,
        reason,
        caller=None,
        entity=None,
        principal=None,
        purpose=None,
        routine_run=None,
    ):
        """Log a refusal the access layer itself cannot attribute (no key)."""
        self._log(
            caller=caller,
            principal=principal,
            entity=entity,
            tool=tool,
            purpose=purpose,
            routine_run=routine_run,
            outcome="refused",
            result_count=0,
            reason=reason,
        )

    def _log_ok(self, ctx, tool, purpose, routine_run, result_count, *, entity=None):
        self._log(
            caller=ctx.key_id,
            principal=ctx.principal,
            entity=ctx.entity if entity is None else entity,
            tool=tool,
            purpose=purpose,
            routine_run=routine_run,
            outcome="ok",
            result_count=result_count,
        )

    def _log_refused(self, ctx, tool, purpose, routine_run, exc, *, entity=None):
        self._log(
            caller=ctx.key_id,
            principal=ctx.principal,
            entity=ctx.entity if entity is None else entity,
            tool=tool,
            purpose=purpose,
            routine_run=routine_run,
            outcome="refused",
            result_count=0,
            reason=f"{type(exc).__name__}: {exc}",
        )


__all__ = ["AccessLayer", "KeyContext", "AuthError", "AccessDenied"]
