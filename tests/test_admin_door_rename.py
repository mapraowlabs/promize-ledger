"""M9 admin tier: ``rename_entity`` through the door, admin-only.

One new door tool, gated in ``AccessLayer.rename_entity`` (not ``_write``, so
there is no writer gate and no read receipt: rename is metadata, not an item
write). v1 grants the capability globally through ``[admin] principals`` in the
config (principal **names**); ``entities.policy.admins`` is also honoured by the
gate but has no grant command, so it is exercised here by writing the policy
directly. The matrix, the refusal path (exactly one refused ``call_log`` row and
nothing else touched), the success path (exactly one ``entity.rename``
``admin_audit`` row with the principal as actor, idempotent no-op) and proof
that events, keys, entity_principals and the per-entity chain head are unchanged
all live here.
"""

from __future__ import annotations

import json
import sqlite3
import unittest
from dataclasses import replace

from ledger.access import AccessLayer, KeyContext
from ledger.errors import (
    AccessDenied,
    AmbiguousAdminRef,
    InvalidEvent,
    UnknownEntity,
)
from ledger.server import McpApplication, TOOL_DEFS

from .util import StoreTestCase


class RenameFixture(StoreTestCase):
    def setUp(self):
        super().setUp()
        # Non-trivial chains on both entities, so "untouched" has something to
        # compare.
        self.open_item()
        self.open_item(entity=self.entity_b, label="B work")

        # The global admin is granted by principal ID in the config.
        self.admin = self.store.create_principal("Operator", "human", actor="admin")
        self.store.config = replace(
            self.store.config, admin_principals=(self.admin,)
        )
        self.access = AccessLayer(self.store)

        # Ordinary principals, none of them admins.
        self.writer = self.store.create_principal("Writer", "agent", actor="admin")
        self.access.grant_role(self.writer, self.entity, "writer", actor="admin")
        self.writer_key, self.writer_secret = self.access.mint_key(
            self.writer, self.entity, "writer", actor="admin"
        )
        self.reader = self.store.create_principal("Reader", "agent", actor="admin")
        self.access.grant_role(self.reader, self.entity, "reader", actor="admin")
        self.reader_key, self.reader_secret = self.access.mint_key(
            self.reader, self.entity, "reader", actor="admin"
        )
        self.coord = self.store.create_principal("Coord", "agent", actor="admin")
        self.coord_key, self.coord_secret = self.access.mint_key(
            self.coord, None, "coordinator", actor="admin"
        )
        # The global admin authenticates with an ordinary key; the capability
        # comes from the config, not from the role.
        self.access.grant_role(self.admin, self.entity, "reader", actor="admin")
        self.admin_key, self.admin_secret = self.access.mint_key(
            self.admin, self.entity, "reader", actor="admin"
        )

    # -- helpers ----------------------------------------------------------

    def ctx(self, secret) -> KeyContext:
        return self.access.authenticate(secret)

    def audit(self, action: str = "entity.rename") -> list[dict]:
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            return [
                dict(r)
                for r in conn.execute(
                    "SELECT actor, action, scope, detail FROM admin_audit "
                    "WHERE action = ? ORDER BY rowid",
                    (action,),
                )
            ]
        finally:
            conn.close()

    def call_log(self, tool: str | None = None, outcome: str | None = None) -> list[dict]:
        sql = "SELECT tool, outcome, entity, principal, reason FROM call_log " \
              "WHERE tool != 'authenticate'"
        params: list = []
        if tool is not None:
            sql += " AND tool = ?"
            params.append(tool)
        if outcome is not None:
            sql += " AND outcome = ?"
            params.append(outcome)
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(sql + " ORDER BY rowid", tuple(params))]
        finally:
            conn.close()

    def snapshot(self) -> dict:
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        try:
            return {
                "events": conn.execute("SELECT COUNT(*) FROM events").fetchone()[0],
                "keys": conn.execute("SELECT COUNT(*) FROM keys").fetchone()[0],
                "members": conn.execute(
                    "SELECT COUNT(*) FROM entity_principals"
                ).fetchone()[0],
                "items": conn.execute("SELECT COUNT(*) FROM items").fetchone()[0],
                "name": conn.execute(
                    "SELECT name FROM entities WHERE entity = ?", (self.entity,)
                ).fetchone()[0],
                "head": self.store.chain_head(self.entity),
                "head_b": self.store.chain_head(self.entity_b),
                "audit": len(self.audit()),
            }
        finally:
            conn.close()

    def set_policy(self, entity: str, policy: dict) -> None:
        self.raw(
            "UPDATE entities SET policy = ? WHERE entity = ?",
            (json.dumps(policy), entity),
        )

    # -- allow matrix -----------------------------------------------------

    def test_a_prn_id_entry_works(self):
        result = self.access.rename_entity(self.ctx(self.admin_secret), self.entity, "Renamed")
        self.assertTrue(result["changed"])
        self.assertEqual(result["entity"], self.entity)
        self.assertEqual(result["name"], "Renamed")
        rows = self.audit()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["actor"], self.admin)
        self.assertEqual(rows[0]["scope"], self.entity)
        detail = json.loads(rows[0]["detail"])
        self.assertEqual(detail, {"from": "Ent A", "to": "Renamed"})

    def test_a_legacy_unique_name_entry_still_works(self):
        self.store.config = replace(
            self.store.config, admin_principals=("Operator",)
        )
        result = self.access.rename_entity(
            self.ctx(self.admin_secret), self.entity, "ByName"
        )
        self.assertTrue(result["changed"])

    def test_a_duplicate_name_principal_cannot_rename(self):
        # F-M9-1: a different principal id sharing the admin's name must not
        # inherit the capability, because the config is keyed by id.
        evil = self.store.create_principal("Operator", "agent", actor="admin")
        self.access.grant_role(evil, self.entity, "reader", actor="admin")
        _, secret = self.access.mint_key(evil, self.entity, "reader", actor="admin")
        self.assertNotEqual(evil, self.admin)
        with self.assertRaises(AccessDenied):
            self.access.rename_entity(self.ctx(secret), self.entity, "Hijacked")
        self.assertEqual(self.snapshot()["name"], "Ent A")

    def test_an_ambiguous_legacy_name_entry_fails_closed(self):
        self.store.config = replace(
            self.store.config, admin_principals=("Operator",)
        )
        self.store.create_principal("Operator", "agent", actor="admin")  # duplicate
        with self.assertRaises(AmbiguousAdminRef):
            self.access.rename_entity(
                self.ctx(self.admin_secret), self.entity, "Ambiguous"
            )
        self.assertEqual(self.snapshot()["name"], "Ent A")
        refused = self.call_log("rename_entity", "refused")
        self.assertEqual(len(refused), 1)
        self.assertIn("matches 2 principals", refused[0]["reason"])
        self.assertEqual(self.audit(), [])

    def test_a_stale_admin_entry_fails_closed(self):
        self.store.config = replace(
            self.store.config,
            admin_principals=("prn_does_not_exist",),
        )
        with self.assertRaises(AmbiguousAdminRef):
            self.access.rename_entity(self.ctx(self.writer_secret), self.entity, "X")
        self.assertEqual(self.snapshot()["name"], "Ent A")

    def test_per_entity_policy_legacy_name_may_rename(self):
        per = self.store.create_principal("Per Entity", "agent", actor="admin")
        self.access.grant_role(per, self.entity, "reader", actor="admin")
        _, secret = self.access.mint_key(per, self.entity, "reader", actor="admin")
        self.set_policy(self.entity, {"admins": ["Per Entity"]})
        result = self.access.rename_entity(self.ctx(secret), self.entity, "By Policy")
        self.assertTrue(result["changed"])
        self.assertEqual(self.audit()[0]["actor"], per)

    def test_per_entity_policy_duplicate_name_fails_closed(self):
        per = self.store.create_principal("Per Entity", "agent", actor="admin")
        self.access.grant_role(per, self.entity, "reader", actor="admin")
        _, secret = self.access.mint_key(per, self.entity, "reader", actor="admin")
        # a second principal sharing the name makes the name entry ambiguous
        self.store.create_principal("Per Entity", "agent", actor="admin")
        self.set_policy(self.entity, {"admins": ["Per Entity"]})
        with self.assertRaises(AmbiguousAdminRef):
            self.access.rename_entity(self.ctx(secret), self.entity, "Ambiguous")

    def test_per_entity_policy_admin_by_id_may_rename(self):
        per = self.store.create_principal("Per Id", "agent", actor="admin")
        self.access.grant_role(per, self.entity, "reader", actor="admin")
        _, secret = self.access.mint_key(per, self.entity, "reader", actor="admin")
        self.set_policy(self.entity, {"admins": [per]})
        result = self.access.rename_entity(self.ctx(secret), self.entity, "By Id")
        self.assertTrue(result["changed"])

    # -- deny matrix ------------------------------------------------------

    def _assert_refused(self, ctx, entity=None, name="Renamed"):
        with self.assertRaises(AccessDenied):
            self.access.rename_entity(ctx, entity or self.entity, name)

    def test_a_writer_is_refused(self):
        self._assert_refused(self.ctx(self.writer_secret))

    def test_a_reader_is_refused(self):
        self._assert_refused(self.ctx(self.reader_secret))

    def test_a_coordinator_is_refused(self):
        self._assert_refused(self.ctx(self.coord_secret))

    def test_a_writer_with_no_role_in_the_target_entity_is_refused(self):
        other = self.store.create_principal("Other", "agent", actor="admin")
        self.access.grant_role(other, self.entity_b, "writer", actor="admin")
        _, secret = self.access.mint_key(other, self.entity_b, "writer", actor="admin")
        self._assert_refused(self.ctx(secret), entity=self.entity)

    def test_a_refusal_is_logged_against_the_target_entity(self):
        # F-M9-2: the caller's entity is entity_b; the target is entity.
        other = self.store.create_principal("Other", "agent", actor="admin")
        self.access.grant_role(other, self.entity_b, "writer", actor="admin")
        _, secret = self.access.mint_key(other, self.entity_b, "writer", actor="admin")
        with self.assertRaises(AccessDenied):
            self.access.rename_entity(self.ctx(secret), self.entity, "X")
        refused = self.call_log("rename_entity", "refused")
        self.assertEqual(len(refused), 1)
        self.assertEqual(refused[0]["entity"], self.entity)

    def test_a_coordinator_refusal_is_attributed_to_the_target_not_null(self):
        with self.assertRaises(AccessDenied):
            self.access.rename_entity(self.ctx(self.coord_secret), self.entity, "X")
        refused = self.call_log("rename_entity", "refused")
        self.assertEqual(len(refused), 1)
        self.assertEqual(refused[0]["entity"], self.entity)

    def test_a_principal_with_no_record_is_refused(self):
        ghost = KeyContext(
            key_id="key_ghost", principal="prn_ghost", entity=self.entity, role="writer"
        )
        self._assert_refused(ghost)

    def test_a_global_admin_on_an_unknown_entity_is_refused_with_unknown_entity(self):
        with self.assertRaises(UnknownEntity):
            self.access.rename_entity(
                self.ctx(self.admin_secret), "no-such-entity", "Renamed"
            )
        refused = self.call_log("rename_entity", "refused")
        self.assertEqual(len(refused), 1)
        self.assertEqual(refused[0]["entity"], "no-such-entity")

    def test_a_duplicate_live_name_is_refused_and_logged(self):
        with self.assertRaises(InvalidEvent):
            self.access.rename_entity(
                self.ctx(self.admin_secret), self.entity, "Ent B"
            )
        self.assertEqual(self.snapshot()["name"], "Ent A")
        refused = self.call_log("rename_entity", "refused")
        self.assertEqual(len(refused), 1)
        self.assertIn("InvalidEvent", refused[0]["reason"])

    def test_a_blank_name_is_refused_and_logged(self):
        with self.assertRaises(InvalidEvent):
            self.access.rename_entity(self.ctx(self.admin_secret), self.entity, "   ")
        self.assertEqual(len(self.call_log("rename_entity", "refused")), 1)

    # -- proof: nothing else is touched -----------------------------------

    def test_a_refusal_writes_exactly_one_row_and_touches_nothing_else(self):
        before = self.snapshot()
        self._assert_refused(self.ctx(self.writer_secret), name="Hacked")
        after = self.snapshot()
        self.assertEqual(after, before)
        refused = self.call_log("rename_entity", "refused")
        self.assertEqual(len(refused), 1)
        self.assertEqual(refused[0]["principal"], self.writer)
        self.assertEqual(self.call_log("rename_entity", "ok"), [])

    def test_a_success_writes_one_audit_row_and_touches_nothing_else(self):
        before = self.snapshot()
        self.access.rename_entity(self.ctx(self.admin_secret), self.entity, "Renamed")
        after = self.snapshot()
        for key in ("events", "keys", "members", "items", "head", "head_b"):
            self.assertEqual(after[key], before[key], key)
        self.assertNotEqual(after["name"], before["name"])
        self.assertEqual(after["audit"], before["audit"] + 1)
        ok = self.call_log("rename_entity", "ok")
        self.assertEqual(len(ok), 1)
        self.assertEqual(ok[0]["principal"], self.admin)
        self.assertEqual(self.call_log("rename_entity", "refused"), [])

    def test_a_noop_rename_changes_nothing_and_writes_no_audit_row(self):
        before = self.snapshot()
        result = self.access.rename_entity(
            self.ctx(self.admin_secret), self.entity, "Ent A"
        )
        self.assertFalse(result["changed"])
        after = self.snapshot()
        self.assertEqual(after, before)
        self.assertEqual(self.audit(), [])
        self.assertEqual(len(self.call_log("rename_entity", "ok")), 1)


# --------------------------------------------------------------- door surface


class RenameDoorTests(RenameFixture):
    def test_rename_entity_is_on_the_door(self):
        names = {tool["name"] for tool in TOOL_DEFS}
        self.assertIn("rename_entity", names)

    def _call(self, secret, arguments):
        app = McpApplication(self.access)
        response = app.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "rename_entity", "arguments": arguments},
            },
            {"Authorization": f"Bearer {secret}"},
        )
        return response["result"]

    def test_a_global_admin_renames_through_the_door(self):
        result = self._call(
            self.admin_secret, {"entity": self.entity, "name": "Renamed"}
        )
        self.assertFalse(result["isError"], result)
        self.assertEqual(result["structuredContent"]["name"], "Renamed")
        self.assertTrue(result["structuredContent"]["changed"])

    def test_a_reader_is_refused_through_the_door(self):
        result = self._call(
            self.reader_secret, {"entity": self.entity, "name": "Renamed"}
        )
        self.assertTrue(result["isError"], result)
        self.assertIn("AccessDenied", result["content"][0]["text"])
        self.assertEqual(self.snapshot()["name"], "Ent A")

    def test_an_unknown_argument_fails_closed(self):
        result = self._call(
            self.admin_secret,
            {"entity": self.entity, "name": "Renamed", "scope": "all"},
        )
        self.assertTrue(result["isError"], result)
        self.assertIn("unknown argument", result["content"][0]["text"])

    def test_the_read_paths_are_unchanged(self):
        # The viewer keys still read; only the admin verb is gated.
        app = McpApplication(self.access)
        for secret, entity in ((self.reader_secret, None), (self.coord_secret, None)):
            response = app.handle(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "list_entities", "arguments": {}},
                },
                {"Authorization": f"Bearer {secret}"},
            )
            self.assertFalse(response["result"]["isError"], response["result"])


if __name__ == "__main__":
    unittest.main()
