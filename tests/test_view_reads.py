"""Phase-2 read-only door tools for the web viewer.

Five reads on top of the M8 pin `6e846f1`, with no schema change and no
migration: ``list_items`` (a status filter), ``list_entities`` (+ counts), a
backup-status read, an approvals view and a trial-report read. Each one is a
read; none opens a write path, uses an approval token or mints a key.

The scope rule is the M8 read rule and is tested on every entity-scoped tool:
a reader/writer sees its own entity, the coordinator sees the non-sensitive
roll-up, the shared entity is readable by any principal, and anything else
fails closed.
"""

from __future__ import annotations

import json
import sqlite3
import unittest

from dataclasses import replace

from ledger import approval, ops
from ledger.access import AccessLayer
from ledger.errors import AccessDenied, InvalidEvent
from ledger.server import McpApplication, TOOL_DEFS

from .util import StoreTestCase

KEY = b"view-reads-approval-key-0123456789"
SHARED = "all"


class ViewReadsFixture(StoreTestCase):
    def setUp(self):
        super().setUp()
        # This fixture opens shared-scope items through the door, so it names
        # its own entity in the config. The built-in default is empty (fail
        # closed), so a fixture that wants the write must opt in.
        self.store.config = replace(
            self.store.config, shared_scope_write_entities=("acme",)
        )
        self.store.create_entity(SHARED, actor="admin", entity_id=SHARED)
        self.acme = self.store.create_entity("acme", actor="admin")
        self.access = AccessLayer(self.store)
        # A shared item's owner must be a member of `all`; this fixture owns
        # shared items as `self.actor`, so give it a live role there.
        self.access.grant_role(self.actor, SHARED, "reader", actor="admin")

        # writer and reader in the fixture's own entity
        self.access.grant_role(self.actor, self.entity, "writer", actor="admin")
        self.writer_key, self.writer_secret = self.access.mint_key(
            self.actor, self.entity, "writer", actor="admin"
        )
        self.reader = self.access.create_principal("Reader", "agent", actor="admin")
        self.access.grant_role(self.reader, self.entity, "reader", actor="admin")
        self.reader_key, self.reader_secret = self.access.mint_key(
            self.reader, self.entity, "reader", actor="admin"
        )
        # a principal in the other entity, to prove the boundary
        self.actor_b = self.access.create_principal("Agent B", "agent", actor="admin")
        self.access.grant_role(self.actor_b, self.entity_b, "writer", actor="admin")
        self.b_key, self.b_secret = self.access.mint_key(
            self.actor_b, self.entity_b, "writer", actor="admin"
        )
        # a writer allowed to write the shared entity (entity name `acme`)
        self.obot = self.access.create_principal("Center", "agent", actor="admin")
        self.access.grant_role(self.obot, self.acme, "writer", actor="admin")
        self.obot_key, self.obot_secret = self.access.mint_key(
            self.obot, self.acme, "writer", actor="admin"
        )
        # the coordinator roll-up
        self.coord = self.access.create_principal("Coord", "agent", actor="admin")
        self.coord_key, self.coord_secret = self.access.mint_key(
            self.coord, None, "coordinator", actor="admin"
        )

        self.store.approval_key = KEY
        self.approver = self.store.create_principal("Approver", "agent", actor="admin")

    # -- helpers ----------------------------------------------------------

    def ctx(self, secret):
        return self.access.authenticate(secret)

    def open_in(self, entity, label, *, owner=None, actor=None, title=None):
        data = {"label": label, "owner": owner or self.actor}
        if title is not None:
            data["title"] = title
        return self.store.append_event(
            entity=entity, actor=actor or self.actor, type="item.opened", data=data
        )

    def close_in(self, item, entity, *, actor=None):
        return self.store.append_event(
            entity=entity,
            actor=actor or self.actor,
            type="item.closed",
            item=item,
            data={},
            expected_version=self.store.item_version(item),
        )

    def authorise(self, entity, item, actor, *, action=None):
        issued = approval.issue_token(
            KEY,
            entity=entity,
            item=item,
            type="payment.authorised",
            approver=self.approver,
            action=action or {},
        )
        return self.store.append_event(
            entity=entity,
            actor=actor,
            type="payment.authorised",
            item=item,
            data={"action": action or {}},
            approval_token=issued["token"],
            expected_version=self.store.item_version(item),
        )

    def execute(self, entity, item, actor):
        version = self.store.item_version(item)
        return self.store.append_event(
            entity=entity,
            actor=actor,
            type="payment.executed",
            item=item,
            data={"authorised_event_id": self.auth_id, "external_ref": "bank:1"},
            expected_version=version,
        )

    def call_log(self, tool=None):
        sql = "SELECT tool, outcome, entity FROM call_log WHERE tool != 'authenticate'"
        params: tuple = ()
        if tool is not None:
            sql += " AND tool = ?"
            params = (tool,)
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(sql + " ORDER BY rowid", params)]
        finally:
            conn.close()


# ------------------------------------------------------------------ list_items


class ListItemsTests(ViewReadsFixture):
    def setUp(self):
        super().setUp()
        self.open_a = self.open_in(self.entity, "A", title="Secret A")
        self.open_b = self.open_in(self.entity, "B")
        self.closed_a = self.open_in(self.entity, "Old")
        self.close_in(self.closed_a["item"], self.entity)

    def test_status_filter_open_closed_all(self):
        for status, expected in (("open", 2), ("closed", 1), ("all", 3)):
            page = self.access.list_items_page(
                self.ctx(self.reader_secret), status=status
            )
            self.assertEqual(len(page["items"]), expected, status)
            self.assertTrue(all("title" in i for i in page["items"]), status)

    def test_default_status_is_open(self):
        page = self.access.list_items_page(self.ctx(self.reader_secret))
        self.assertEqual(len(page["items"]), 2)

    def test_a_reader_never_sees_another_entity(self):
        self.open_in(self.entity_b, "B's work", actor=self.actor_b)
        page = self.access.list_items_page(
            self.ctx(self.reader_secret), status="all"
        )
        self.assertEqual(len(page["items"]), 3)
        self.assertNotIn("B's work", [i["label"] for i in page["items"]])

    def test_the_coordinator_gets_the_non_sensitive_projection(self):
        page = self.access.list_items_page(
            self.ctx(self.coord_secret), status="all"
        )
        self.assertEqual(len(page["items"]), 3)
        for item in page["items"]:
            self.assertNotIn("title", item)
            self.assertIn("item", item)
            self.assertIn("label", item)

    def test_a_bad_status_fails_closed_and_is_logged(self):
        with self.assertRaises(InvalidEvent) as caught:
            self.access.list_items_page(
                self.ctx(self.reader_secret), status="dropped"
            )
        self.assertIn("status must be one of", str(caught.exception))
        self.assertTrue(
            any(
                r["tool"] == "list_items" and r["outcome"] == "refused"
                for r in self.call_log()
            )
        )

    def test_scope_all_lists_the_shared_entity_for_any_principal(self):
        self.access.open_item(
            self.ctx(self.obot_secret),
            {"label": "Fleet rule", "owner": self.actor},
            scope=SHARED,
        )
        own = self.access.list_items_page(
            self.ctx(self.reader_secret), status="all"
        )
        shared = self.access.list_items_page(
            self.ctx(self.reader_secret), scope=SHARED
        )
        self.assertEqual(len(own["items"]), 3)
        self.assertEqual([i["label"] for i in shared["items"]], ["Fleet rule"])
        self.assertEqual(self.call_log("list_items")[-1]["entity"], SHARED)

    def test_a_bogus_scope_is_refused(self):
        with self.assertRaises(InvalidEvent):
            self.access.list_items_page(
                self.ctx(self.reader_secret), scope="acme"
            )


# --------------------------------------------------------------- list_entities


class ListEntitiesTests(ViewReadsFixture):
    def setUp(self):
        super().setUp()
        self.open_in(self.entity, "A")
        closed = self.open_in(self.entity, "B")
        self.close_in(closed["item"], self.entity)
        self.open_in(self.entity_b, "other", actor=self.actor_b)

    def test_a_reader_sees_only_its_own_entity_and_counts(self):
        result = self.access.list_entities(self.ctx(self.reader_secret))
        self.assertEqual(len(result["entities"]), 1)
        entry = result["entities"][0]
        self.assertEqual(entry["entity"], self.entity)
        self.assertEqual(entry["counts"], {"open": 1, "closed": 1, "total": 2})

    def test_the_coordinator_sees_the_live_rollup(self):
        result = self.access.list_entities(self.ctx(self.coord_secret))
        by_id = {e["entity"]: e for e in result["entities"]}
        self.assertIn(self.entity, by_id)
        self.assertIn(self.entity_b, by_id)
        self.assertIn(SHARED, by_id)
        self.assertIn(self.acme, by_id)
        self.assertEqual(by_id[self.entity_b]["counts"]["total"], 1)
        self.assertEqual(by_id[SHARED]["counts"]["total"], 0)

    def test_scope_all_sees_only_the_shared_entity(self):
        result = self.access.list_entities(
            self.ctx(self.reader_secret), scope=SHARED
        )
        self.assertEqual([e["entity"] for e in result["entities"]], [SHARED])
        self.assertEqual(self.call_log("list_entities")[-1]["entity"], SHARED)

    def test_a_bogus_scope_is_refused(self):
        with self.assertRaises(InvalidEvent):
            self.access.list_entities(self.ctx(self.reader_secret), scope="nope")


# ----------------------------------------------------------------- approvals


class ApprovalsTests(ViewReadsFixture):
    def setUp(self):
        super().setUp()
        self.item_a = self.open_in(self.entity, "A")
        self.auth = self.authorise(self.entity, self.item_a["item"], self.actor)
        self.auth_id = self.auth["id"]

    def test_the_queue_shows_an_authorised_action_with_no_outcome(self):
        # consuming the token wrote one `approval_nonces` audit row, so the
        # history already has it; the queue is the subset without an outcome.
        result = self.access.approvals(self.ctx(self.reader_secret))
        self.assertEqual(result["queue_count"], 1)
        self.assertEqual(result["history_count"], 1)
        entry = result["queue"][0]
        self.assertEqual(entry["entity"], self.entity)
        self.assertEqual(entry["item"], self.item_a["item"])
        self.assertEqual(entry["type"], "payment.authorised")
        self.assertEqual(entry["approver"], self.approver)

    def test_an_outcome_moves_it_from_queue_to_history(self):
        self.execute(self.entity, self.item_a["item"], self.actor)
        result = self.access.approvals(self.ctx(self.reader_secret))
        self.assertEqual(result["queue"], [])
        self.assertEqual(result["queue_count"], 0)
        self.assertEqual(result["history_count"], 1)
        self.assertEqual(result["history"][0]["event_id"], self.auth_id)
        row = result["history"][0]
        self.assertEqual(row["approver"], self.approver)
        self.assertEqual(row["type"], "payment.authorised")

    def test_the_coordinator_rollup_hides_approver_and_action(self):
        item_b = self.open_in(self.entity_b, "B", actor=self.actor_b)
        self.authorise(self.entity_b, item_b["item"], self.actor_b, action={"amount": 5})
        result = self.access.approvals(self.ctx(self.coord_secret))
        self.assertEqual(result["queue_count"], 2)
        for entry in result["queue"]:
            self.assertEqual(
                set(entry), {"event_id", "item", "type", "authorised_at"}
            )
        self.assertNotIn("amount", json.dumps(result))

    def test_a_reader_never_sees_another_entity(self):
        item_b = self.open_in(self.entity_b, "B", actor=self.actor_b)
        self.authorise(self.entity_b, item_b["item"], self.actor_b)
        result = self.access.approvals(self.ctx(self.reader_secret))
        self.assertEqual(result["queue_count"], 1)
        self.assertEqual(result["queue"][0]["item"], self.item_a["item"])

    def test_no_approval_token_is_returned(self):
        result = self.access.approvals(self.ctx(self.reader_secret))
        self.assertNotIn("approval", json.dumps(result))
        self.assertNotIn("token", json.dumps(result))

    def test_shared_scope_approvals_are_readable_by_any_principal(self):
        shared_item = self.open_in(SHARED, "rule", actor=self.obot)
        self.authorise(SHARED, shared_item["item"], self.obot)
        result = self.access.approvals(self.ctx(self.reader_secret), scope=SHARED)
        self.assertEqual(result["queue_count"], 1)
        self.assertEqual(result["queue"][0]["entity"], SHARED)


# --------------------------------------------------------------- backup_status


class BackupStatusTests(ViewReadsFixture):
    def _make_backup(self):
        dest = self.base / "backups" / ops.backup_name()
        return ops.backup_db(self.db_path, dest)

    def test_the_coordinator_reads_the_latest_backup(self):
        self.open_in(self.entity, "A")
        made = self._make_backup()
        result = self.access.backup_status(self.ctx(self.coord_secret))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["backup"]["name"], made["path"].split("/")[-1])
        self.assertGreater(result["backup"]["bytes"], 0)
        self.assertTrue(result["backup"]["at"].endswith("Z"))
        self.assertIn(self.entity, result["chain"]["heads"])
        self.assertTrue(result["verified"]["content_matches"])
        self.assertEqual(result["reason"], None)

    def test_a_reader_is_refused_and_the_refusal_is_logged(self):
        self._make_backup()
        with self.assertRaises(AccessDenied):
            self.access.backup_status(self.ctx(self.reader_secret))
        self.assertTrue(
            any(
                r["tool"] == "backup_status" and r["outcome"] == "refused"
                for r in self.call_log()
            )
        )

    def test_no_backup_is_a_typed_result_not_an_error(self):
        result = self.access.backup_status(self.ctx(self.coord_secret))
        self.assertFalse(result["ok"])
        self.assertIsNone(result["backup"])
        self.assertIn("no backup found", result["reason"])


# --------------------------------------------------------------- trial_report


class TrialReportTests(ViewReadsFixture):
    def test_the_coordinator_gets_the_report_without_writing(self):
        result = self.access.trial_report(self.ctx(self.coord_secret))
        self.assertTrue(result["ok"], result)
        self.assertIn("# promize.ai fleet trial report", result["markdown"])
        self.assertTrue(result["chain"]["ok"])

    def test_a_reader_is_refused_and_the_refusal_is_logged(self):
        with self.assertRaises(AccessDenied):
            self.access.trial_report(self.ctx(self.reader_secret))
        self.assertTrue(
            any(
                r["tool"] == "trial_report" and r["outcome"] == "refused"
                for r in self.call_log()
            )
        )


# --------------------------------------------------------------- door surface


class DoorSurfaceTests(ViewReadsFixture):
    def test_the_new_tools_are_on_the_door(self):
        names = {tool["name"] for tool in TOOL_DEFS}
        self.assertEqual(
            names & {
                "list_items",
                "list_entities",
                "backup_status",
                "approvals",
                "trial_report",
            },
            {"list_items", "list_entities", "backup_status", "approvals", "trial_report"},
        )

    def test_list_items_runs_through_the_door(self):
        self.open_in(self.entity, "A")
        app = McpApplication(self.access)
        response = app.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "list_items", "arguments": {"status": "all"}},
            },
            {"Authorization": f"Bearer {self.reader_secret}"},
        )
        result = response["result"]
        self.assertFalse(result["isError"], result)
        self.assertEqual(len(result["structuredContent"]["items"]), 1)

    def test_an_unknown_argument_fails_closed(self):
        app = McpApplication(self.access)
        response = app.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "backup_status",
                    "arguments": {"scope": SHARED},
                },
            },
            {"Authorization": f"Bearer {self.coord_secret}"},
        )
        result = response["result"]
        self.assertTrue(result["isError"], result)
        self.assertIn("unknown argument", result["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
