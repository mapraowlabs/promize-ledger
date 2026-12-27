"""M7 read receipt: a writer's write needs a recent successful read first.

The recipe: a successful write by a writer in
entity E is refused unless the same principal logged a successful content read
(``list_open``, ``list_items`` or ``get``) in E inside
``[read_receipt] window_seconds``. Same principal, same entity. A refusal is a typed ``ReadReceiptRequired`` logged in ``call_log``, not
a silently empty result, and the gate runs before the store write so it cannot
half-write.

The receipt is deliberately off in the shared fixture (``StoreTestCase``), so
each test here turns it on for the case it exercises; a test also pins the
config default (on, 900 s) and that a config can switch it off.
"""

from __future__ import annotations

import sqlite3
import unittest
from dataclasses import replace
from pathlib import Path

from ledger.access import AccessLayer
from ledger.config import Config
from ledger.errors import ReadReceiptRequired
from ledger.ids import utcnow_iso
from ledger.server import McpApplication

from .util import MIGRATIONS, StoreTestCase


class ReceiptTestCase(StoreTestCase):
    def setUp(self):
        super().setUp()
        self.access = AccessLayer(self.store)
        self.access.grant_role(self.actor, self.entity, "writer", actor="admin")
        self.key, self.secret = self.access.mint_key(
            self.actor, self.entity, "writer", actor="admin"
        )
        # A second writer in the same entity, to prove a read by one principal
        # never authorises a write by another.
        self.other = self.access.create_principal("Agent B", "agent", actor="admin")
        self.access.grant_role(self.other, self.entity, "writer", actor="admin")
        self.other_key, self.other_secret = self.access.mint_key(
            self.other, self.entity, "writer", actor="admin"
        )

    def ctx(self, secret):
        return self.access.authenticate(secret)

    def open_item(self, secret, label="Invoice"):
        ctx = self.ctx(secret)
        return self.access.open_item(ctx, {"label": label, "owner": ctx.principal})

    def read(self, secret):
        ctx = self.ctx(secret)
        return self.access.list_open_page(ctx)

    def receipts(self, principal=None):
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            sql = (
                "SELECT principal, entity, tool, outcome, reason FROM call_log "
                "WHERE tool IN ('list_open', 'list_items', 'get')"
            )
            params: tuple = ()
            if principal is not None:
                sql += " AND principal = ?"
                params = (principal,)
            return [dict(r) for r in conn.execute(sql, params)]
        finally:
            conn.close()

    def refusals(self):
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            return [
                dict(r)
                for r in conn.execute(
                    "SELECT principal, entity, tool, outcome, reason FROM call_log "
                    "WHERE outcome != 'ok' ORDER BY rowid"
                )
            ]
        finally:
            conn.close()

    def item_count(self) -> int:
        conn = sqlite3.connect(str(self.db_path))
        try:
            return conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        finally:
            conn.close()

    def chain_head(self, entity=None) -> str:
        return self.store.chain_head(entity or self.entity)


class ReceiptConfigTests(unittest.TestCase):
    def _config(self, body: str) -> Config:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.toml"
            path.write_text(body, encoding="utf-8")
            return Config.load(path, base=Path(tmp))

    def test_default_is_on_with_a_fifteen_minute_window(self):
        config = self._config("[store]\ndb_path = 'l.db'\n")
        self.assertTrue(config.read_receipt_enabled)
        self.assertEqual(config.read_receipt_window_seconds, 900)

    def test_a_config_can_switch_it_off(self):
        config = self._config("[read_receipt]\nenabled = false\nwindow_seconds = 60\n")
        self.assertFalse(config.read_receipt_enabled)
        self.assertEqual(config.read_receipt_window_seconds, 60)

    def test_the_shipped_example_config_enables_it(self):
        example = (
            Path(__file__).resolve().parents[1] / "config" / "ledger.example.toml"
        ).read_text(encoding="utf-8")
        self.assertIn("[read_receipt]", example)
        self.assertIn("enabled = true", example)
        self.assertIn("window_seconds = 900", example)


class ReadReceiptTests(ReceiptTestCase):
    def test_no_receipt_is_refused_and_logged_and_writes_nothing(self):
        self.set_read_receipt(True)
        with self.assertRaises(ReadReceiptRequired) as caught:
            self.open_item(self.secret)
        self.assertIn("read first, then write", str(caught.exception))
        self.assertEqual(self.item_count(), 0, "the refusal half-wrote")
        self.assertEqual(self.chain_head(), "", "the refusal touched the chain")
        refusals = self.refusals()
        self.assertEqual(len(refusals), 1, refusals)
        self.assertEqual(refusals[0]["tool"], "open")
        self.assertEqual(refusals[0]["principal"], self.actor)
        self.assertEqual(refusals[0]["entity"], self.entity)
        self.assertTrue(refusals[0]["reason"].startswith("ReadReceiptRequired"))

    def test_a_successful_list_open_then_a_write_passes(self):
        self.set_read_receipt(True)
        self.read(self.secret)
        event = self.open_item(self.secret)
        self.assertEqual(event["type"], "item.opened")
        self.assertEqual(self.item_count(), 1)

    def test_a_successful_get_then_a_write_passes(self):
        self.set_read_receipt(True)
        ctx = self.ctx(self.secret)
        # a `get` for an item in the entity still counts as the receipt
        self.access.get_page(ctx, "itm_unknown")
        event = self.open_item(self.secret)
        self.assertEqual(event["type"], "item.opened")

    def test_a_successful_list_items_then_a_write_passes(self):
        # `list_items` is a content read of the same entity, so it satisfies
        # the same receipt as `list_open`/`get` (Alpha Writer's M7 feedback).
        self.set_read_receipt(True)
        page = self.access.list_items_page(self.ctx(self.secret))
        self.assertEqual(page["items"], [])
        event = self.open_item(self.secret)
        self.assertEqual(event["type"], "item.opened")
        self.assertEqual(self.item_count(), 1)

    def test_a_stale_receipt_is_refused(self):
        # A read happened, but it is older than the window: a negative window
        # puts the cutoff in the future, so no read can be recent enough. The
        # append-only call log means ageing a receipt cannot be done by editing
        # a row, and this states the case exactly.
        self.read(self.secret)
        self.assertEqual(len(self.receipts(self.actor)), 1)
        self.set_read_receipt(True, window_seconds=-5)
        with self.assertRaises(ReadReceiptRequired):
            self.open_item(self.secret)
        self.assertEqual(self.item_count(), 0)

    def test_a_receipt_from_another_principal_is_refused(self):
        self.set_read_receipt(True)
        self.read(self.other_secret)  # principal B reads entity E
        with self.assertRaises(ReadReceiptRequired):
            self.open_item(self.secret)  # principal A writes entity E

    def test_a_receipt_in_another_entity_is_refused(self):
        # The same principal, writer in two entities, with two keys.
        self.access.grant_role(self.actor, self.entity_b, "writer", actor="admin")
        key_b, secret_b = self.access.mint_key(
            self.actor, self.entity_b, "writer", actor="admin"
        )
        self.set_read_receipt(True)
        self.read(self.secret)  # a read in entity A
        ctx_b = self.ctx(secret_b)
        with self.assertRaises(ReadReceiptRequired):
            self.access.open_item(ctx_b, {"label": "Other", "owner": self.actor})
        self.assertEqual(self.store.count_events(self.entity_b), 0)

    def test_enabled_false_passes_without_a_read(self):
        self.set_read_receipt(False)
        event = self.open_item(self.secret)
        self.assertEqual(event["type"], "item.opened")

    def test_one_receipt_covers_writes_inside_the_window(self):
        # The receipt is a time window, not a single-use token: that is the
        # documented limit (it proves a read call happened, not that it was
        # understood). A second write inside the window needs no new read.
        self.set_read_receipt(True)
        self.read(self.secret)
        event = self.open_item(self.secret)
        ctx = self.ctx(self.secret)
        item = self.store.get_item(event["item"])
        closed = self.access.close(ctx, event["item"], item["version_token"])
        self.assertEqual(closed["type"], "item.closed")
        self.assertEqual(len(self.receipts(self.actor)), 1)


class ReceiptDoorTests(ReceiptTestCase):
    """The MCP door returns a typed error and logs it, never a fake success."""

    def setUp(self):
        super().setUp()
        self.app = McpApplication(self.access)

    def call(self, name, args, secret):
        response = self.app.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": args},
            },
            {"Authorization": f"Bearer {secret}"},
        )
        return response["result"]

    def test_the_door_refuses_with_the_typed_error(self):
        self.set_read_receipt(True)
        result = self.call(
            "open", {"label": "Invoice", "owner": self.actor}, self.secret
        )
        self.assertTrue(result["isError"])
        self.assertIn("ReadReceiptRequired", result["content"][0]["text"])
        self.assertEqual(len(self.refusals()), 1, "the refusal was not logged once")

    def test_read_then_write_through_the_door(self):
        self.set_read_receipt(True)
        self.call("list_open", {}, self.secret)
        result = self.call(
            "open", {"label": "Invoice", "owner": self.actor}, self.secret
        )
        self.assertFalse(result["isError"], result)
        self.assertEqual(result["structuredContent"]["type"], "item.opened")

    def test_a_reused_source_is_marked_deduped_not_a_silent_no_op(self):
        # Alpha Writer's second point: reusing a source must not look like a fresh open.
        self.set_read_receipt(True)
        self.call("list_open", {}, self.secret)
        first = self.call(
            "open",
            {"label": "Invoice", "owner": self.actor, "source": "mail:1"},
            self.secret,
        )["structuredContent"]
        self.assertNotIn("deduped", first)
        second = self.call(
            "open",
            {"label": "Invoice again", "owner": self.actor, "source": "mail:1"},
            self.secret,
        )["structuredContent"]
        self.assertTrue(second.get("deduped"), second)
        self.assertEqual(second["item"], first["item"])
        self.assertEqual(self.item_count(), 1, "a deduped open created an item")


if __name__ == "__main__":
    unittest.main()
