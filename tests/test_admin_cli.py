"""M6: the local admin CLI lookups an operator depends on.

A provisioner resolves a principal or entity by name before it decides
whether to create or mint, so `list-entities` and `list-principals` must return
the metadata it needs (and never a secret).
"""

from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ledger import admin_cli
from ledger.access import AccessLayer
from ledger.config import Config
from ledger.errors import InvalidEvent, UnknownEntity
from ledger.store import LedgerStore

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


class AdminCliListTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.db = self.base / "ledger.db"
        self.config = self.base / "ledger.toml"
        self.config.write_text(f'[store]\ndb_path = "{self.db}"\n', encoding="utf-8")
        store = LedgerStore.open(self.db)
        try:
            self.entity = store.create_entity("Ent A", actor="admin")
            self.principal = store.create_principal("Agent A", "agent", actor="admin")
        finally:
            store.close()

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, argv):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = admin_cli.main(argv + ["--config", str(self.config)])
        return code, json.loads(buffer.getvalue())

    def test_list_entities_returns_metadata(self):
        code, out = self._run(["list-entities"])
        self.assertEqual(code, 0)
        rows = {e["entity"]: e for e in out["entities"]}
        self.assertIn(self.entity, rows)
        self.assertEqual(rows[self.entity]["name"], "Ent A")

    def test_list_principals_returns_kind_and_name(self):
        code, out = self._run(["list-principals"])
        self.assertEqual(code, 0)
        rows = {p["principal"]: p for p in out["principals"]}
        self.assertIn(self.principal, rows)
        self.assertEqual(rows[self.principal]["kind"], "agent")
        self.assertEqual(rows[self.principal]["name"], "Agent A")

    def test_list_commands_never_return_a_secret(self):
        code, out = self._run(["list-entities"])
        self.assertEqual(code, 0)
        self.assertNotIn("secret", json.dumps(out))
        code, out = self._run(["list-principals"])
        self.assertEqual(code, 0)
        self.assertNotIn("secret", json.dumps(out))


class AdminCliRenameEntityTests(unittest.TestCase):
    """`rename-entity`: display name only, and byte-identical everywhere else."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.db = self.base / "ledger.db"
        self.config = self.base / "ledger.toml"
        self.config.write_text(f'[store]\ndb_path = "{self.db}"\n', encoding="utf-8")
        store = LedgerStore.open(
            self.db,
            config=Config(
                db_path=self.db,
                migrations_dir=MIGRATIONS,
                anchor_dir=self.base / "anchors",
                backup_dir=self.base / "backups",
                read_receipt_enabled=False,
                read_receipt_require_shared=False,
            ),
        )
        try:
            self.entity = store.create_entity("example", actor="admin")
            self.alpha = store.create_entity("alpha", actor="admin")
            self.principal = store.create_principal("Agent A", "agent", actor="admin")
            access = AccessLayer(store)
            access.grant_role(self.principal, self.entity, "writer", actor="admin")
            self.key_id, _ = access.mint_key(
                self.principal, self.entity, "writer", actor="admin"
            )
            store.append_event(
                entity=self.entity,
                actor=self.principal,
                type="item.opened",
                data={"label": "Invoice", "title": "T", "owner": self.principal},
            )
        finally:
            store.close()

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, argv):
        if argv and argv[0] == "rename-entity":
            argv = argv + ["--actor", "admin"]
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = admin_cli.main(argv + ["--config", str(self.config)])
        return code, json.loads(buffer.getvalue())

    def raw_query(self, sql, params=()):
        conn = sqlite3.connect(str(self.db))
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def _snapshot(self):
        """Every row the rename must not touch, in a stable order."""
        return {
            "items": self.raw_query(
                "SELECT * FROM items WHERE entity = ? ORDER BY item", (self.entity,)
            ),
            "keys": self.raw_query(
                "SELECT * FROM keys WHERE entity = ? ORDER BY key_id", (self.entity,)
            ),
            "events": self.raw_query(
                "SELECT id, seq, hash, prev FROM events WHERE entity = ? ORDER BY seq",
                (self.entity,),
            ),
            "entity_principals": self.raw_query(
                "SELECT * FROM entity_principals WHERE entity = ? ORDER BY principal",
                (self.entity,),
            ),
            "principals": self.raw_query(
                "SELECT principal, kind, name FROM principals ORDER BY principal"
            ),
            "entity_meta": self.raw_query(
                "SELECT entity, policy, created_at, created_by, revoked_at "
                "FROM entities WHERE entity = ?",
                (self.entity,),
            ),
        }

    def test_rename_happy_path_changes_only_the_display_name(self):
        code, out = self._run(
            ["rename-entity", "--entity", "example", "--name", "acme"]
        )
        self.assertEqual(code, 0)
        self.assertTrue(out["ok"])
        self.assertTrue(out["changed"])
        self.assertEqual(out["entity"], self.entity)
        self.assertEqual(out["name"], "acme")
        self.assertEqual(out["previous_name"], "example")

        code, listing = self._run(["list-entities"])
        self.assertEqual(code, 0)
        names = {e["entity"]: e["name"] for e in listing["entities"]}
        self.assertEqual(names[self.entity], "acme")
        self.assertEqual(names[self.alpha], "alpha")

        audit = self.raw_query(
            "SELECT action, scope FROM admin_audit WHERE action = 'entity.rename'"
        )
        self.assertEqual(audit, [("entity.rename", self.entity)])

    def test_rename_accepts_the_entity_id_too(self):
        code, out = self._run(
            ["rename-entity", "--entity", self.entity, "--name", "acme"]
        )
        self.assertEqual(code, 0)
        self.assertTrue(out["changed"])
        self.assertEqual(out["entity"], self.entity)

    def test_unknown_entity_refused(self):
        with self.assertRaises(UnknownEntity):
            self._run(["rename-entity", "--entity", "ghost", "--name", "acme"])

    def test_name_collision_refused(self):
        with self.assertRaises(InvalidEvent):
            self._run(["rename-entity", "--entity", "example", "--name", "alpha"])
        row = self.raw_query(
            "SELECT name FROM entities WHERE entity = ?", (self.entity,)
        )
        self.assertEqual(row, [("example",)])

    def test_empty_new_name_refused(self):
        with self.assertRaises(InvalidEvent):
            self._run(["rename-entity", "--entity", "example", "--name", "   "])

    def test_padded_name_is_trimmed(self):
        code, out = self._run(
            ["rename-entity", "--entity", "example", "--name", "  acme  "]
        )
        self.assertEqual(code, 0)
        self.assertTrue(out["changed"])
        self.assertEqual(out["name"], "acme")
        self.assertEqual(
            self.raw_query("SELECT name FROM entities WHERE entity = ?", (self.entity,)),
            [("acme",)],
        )
        detail = self.raw_query(
            "SELECT detail FROM admin_audit WHERE action = 'entity.rename'"
        )
        self.assertEqual(json.loads(detail[0][0]), {"from": "example", "to": "acme"})

    def test_reserved_all_name_refused(self):
        with self.assertRaises(InvalidEvent):
            self._run(["rename-entity", "--entity", "example", "--name", "all"])
        self.assertEqual(
            self.raw_query("SELECT name FROM entities WHERE entity = ?", (self.entity,)),
            [("example",)],
        )

    def test_idempotent_when_the_name_is_unchanged(self):
        self._run(["rename-entity", "--entity", "example", "--name", "acme"])
        code, out = self._run(
            ["rename-entity", "--entity", "acme", "--name", "acme"]
        )
        self.assertEqual(code, 0)
        self.assertFalse(out["changed"])
        self.assertEqual(out["previous_name"], "acme")
        count = self.raw_query(
            "SELECT COUNT(*) FROM admin_audit WHERE action = 'entity.rename'"
        )
        self.assertEqual(count, [(1,)])

    def test_items_keys_and_chain_are_byte_identical(self):
        before = self._snapshot()
        code, out = self._run(
            ["rename-entity", "--entity", self.entity, "--name", "acme"]
        )
        self.assertEqual(code, 0)
        self.assertTrue(out["changed"])
        self.assertEqual(self._snapshot(), before)
        head = self.raw_query(
            "SELECT hash FROM events WHERE entity = ? ORDER BY seq DESC LIMIT 1",
            (self.entity,),
        )
        self.assertEqual(head[0][0], before["events"][-1][2])


if __name__ == "__main__":
    unittest.main()
