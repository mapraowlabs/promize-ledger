"""M8 shared scope `entity:all` and read before acting.

The design is the M8 shared-scope spec. The
tests below cover every refusal path the brief names, because each one is a
boundary that matters:

* a `scope` other than `all` fails closed with a typed error, never a traceback;
* an Alpha or Beta writer may read the shared entity but may not write it;
* with `require_shared`, a write needs the shared read *and* the own-entity read,
  and a write in `all` collapses both to the single shared read;
* a shared read is logged against `all`, never the caller's own entity;
* the coordinator reads everything and still writes nothing;
* a call with no key gets nothing.

The ledger gates ledger writes only: a chat reply, a message or an email is not
observable here, and a receipt proves a read call happened, not that the model
applied it. That limit is documented in the code and in the docs, not tested.
"""

from __future__ import annotations

import sqlite3
import unittest

from dataclasses import replace

from ledger.access import AccessLayer, KeyContext
from ledger.config import Config
from ledger.errors import (
    AccessDenied,
    InvalidEvent,
    ReadReceiptRequired,
    UnknownItem,
)
from ledger.server import McpApplication, TOOL_DEFS, tool_defs_for

from .util import MIGRATIONS, StoreTestCase

SHARED = "all"
# Every tool whose input carries an entity scope: the M8 six, plus the
# phase-2 viewer reads that can name the shared entity.
SCOPE_TOOLS = {
    "open",
    "transition",
    "close",
    "list_open",
    "get",
    "batch_verify",
    "list_items",
    "list_entities",
    "approvals",
}


class SharedFixture(StoreTestCase):
    """One store with the shared entity, a acme writer, a Alpha writer."""

    def setUp(self):
        super().setUp()
        # This fixture exercises the shared-write boundary, so it lists its own
        # entity name explicitly. The built-in default is empty (fail closed),
        # so a test that wants a writer to be allowed must name it.
        self.store.config = replace(
            self.store.config, shared_scope_write_entities=("acme",)
        )
        # the reserved shared entity: id and name are both `all`
        self.store.create_entity(SHARED, actor="admin", entity_id=SHARED)
        # the three businesses by name, as a fleet manifest has them: the
        # config's write_entities lists names, not opaque ids.
        self.acme = self.store.create_entity("acme", actor="admin")
        self.alpha = self.store.create_entity("Alpha", actor="admin")
        self.beta = self.store.create_entity("Beta", actor="admin")
        self.access = AccessLayer(self.store)

        self.access.grant_role(self.actor, self.acme, "writer", actor="admin")
        # A shared item's owner must be a member of `all`; this fixture owns
        # shared items as `self.actor` and reassigns to `self.reader`, so give
        # both a live role there.
        self.access.grant_role(self.actor, SHARED, "reader", actor="admin")
        self.acme_key, self.acme_secret = self.access.mint_key(
            self.actor, self.acme, "writer", actor="admin"
        )
        self.alpha_agent = self.access.create_principal("Alpha Agent", "agent", actor="admin")
        self.access.grant_role(self.alpha_agent, self.alpha, "writer", actor="admin")
        self.alpha_key, self.alpha_secret = self.access.mint_key(
            self.alpha_agent, self.alpha, "writer", actor="admin"
        )
        self.beta_agent = self.access.create_principal("Beta Agent", "agent", actor="admin")
        self.access.grant_role(
            self.beta_agent, self.beta, "writer", actor="admin"
        )
        self.beta_key, self.beta_secret = self.access.mint_key(
            self.beta_agent, self.beta, "writer", actor="admin"
        )
        self.reader = self.access.create_principal("Reader", "agent", actor="admin")
        self.access.grant_role(self.reader, self.acme, "reader", actor="admin")
        # a shared member too, as the reassignment target for shared items
        self.access.grant_role(self.reader, SHARED, "reader", actor="admin")
        self.reader_key, self.reader_secret = self.access.mint_key(
            self.reader, self.acme, "reader", actor="admin"
        )
        self.coord = self.access.create_principal("Coord", "agent", actor="admin")
        self.coord_key, self.coord_secret = self.access.mint_key(
            self.coord, None, "coordinator", actor="admin"
        )

    # -- helpers ----------------------------------------------------------

    def ctx(self, secret):
        return self.access.authenticate(secret)

    def read_shared(self, secret, *, routine_run=None):
        return self.access.list_open_page(
            self.ctx(secret), scope=SHARED, routine_run=routine_run
        )

    def open_shared(self, secret, label="rule", owner=None, **kwargs):
        return self.access.open_item(
            self.ctx(secret),
            {"label": label, "owner": owner or self.actor},
            scope=SHARED,
            **kwargs,
        )

    def read_own(self, secret, *, routine_run=None):
        return self.access.list_open_page(
            self.ctx(secret), routine_run=routine_run
        )

    def rows(self, sql: str, params: tuple = ()) -> list[dict]:
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(sql, params)]
        finally:
            conn.close()

    def call_log(self, *, tool=None) -> list[dict]:
        sql = (
            "SELECT entity, tool, outcome, principal, reason FROM call_log "
            "WHERE tool != 'authenticate'"
        )
        params: tuple = ()
        if tool is not None:
            sql += " AND tool = ?"
            params = (tool,)
        return self.rows(sql + " ORDER BY rowid", params)

    def events_in(self, entity: str) -> list[dict]:
        return self.rows(
            "SELECT id, type, actor, source FROM events WHERE entity = ?", (entity,)
        )


class ConfigTests(SharedFixture):
    def test_the_defaults_are_the_m8_decision(self):
        config = Config(
            db_path=self.db_path,
            migrations_dir=MIGRATIONS,
            anchor_dir=self.base / "anchors",
        )
        self.assertTrue(config.read_receipt_require_shared)
        self.assertEqual(config.shared_scope_name, "all")
        # fail closed: config is the only source, and the built-in default is
        # empty, so no entity may write the shared scope until an operator
        # lists names in `[shared_scope] write_entities`.
        self.assertEqual(tuple(config.shared_scope_write_entities), ())

    def test_a_config_can_change_the_shared_scope(self):
        path = self.base / "cfg.toml"
        path.write_text(
            "[shared_scope]\nname = 'fleet'\nwrite_entities = ['a', 'b']\n"
            "[read_receipt]\nrequire_shared = false\n",
            encoding="utf-8",
        )
        config = Config.load(path, base=self.base)
        self.assertEqual(config.shared_scope_name, "fleet")
        self.assertEqual(tuple(config.shared_scope_write_entities), ("a", "b"))
        self.assertFalse(config.read_receipt_require_shared)

    def test_the_shipped_example_config_carries_both_blocks(self):
        name = "ledger.example.toml"
        text = (MIGRATIONS.parent / "config" / name).read_text(encoding="utf-8")
        self.assertIn("[shared_scope]", text, name)
        self.assertIn('name = "all"', text, name)
        # the agnostic default: an empty list, never a live entity name.
        self.assertIn("write_entities = []", text, name)
        self.assertIn("require_shared = true", text, name)

    def test_no_migration_was_added_for_the_shared_scope(self):
        # `all` is an ordinary entities row and its items are ordinary events.
        migrations = sorted(p.name for p in MIGRATIONS.glob("*.sql"))
        self.assertEqual(migrations[-1], "0006_call_log_at.sql", migrations)
        for path in MIGRATIONS.glob("*.sql"):
            self.assertNotIn("shared", path.read_text(encoding="utf-8").lower())


class DoorSchemaTests(SharedFixture):
    def test_only_the_entity_scoped_tools_accept_scope(self):
        for tool in TOOL_DEFS:
            props = tool["inputSchema"]["properties"]
            if tool["name"] in SCOPE_TOOLS:
                self.assertIn("scope", props, tool["name"])
                self.assertEqual(props["scope"].get("enum"), ["all"], tool["name"])
            else:
                self.assertNotIn("scope", props, tool["name"])

    def test_the_door_refuses_another_scope_value_typed(self):
        app = McpApplication(self.access)
        for name, args in (
            ("list_open", {"scope": "alpha"}),
            ("open", {"label": "x", "owner": self.actor, "scope": "acme"}),
        ):
            response = app.handle(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": args},
                },
                {"Authorization": f"Bearer {self.acme_secret}"},
            )
            result = response["result"]
            self.assertTrue(result["isError"], result)
            text = result["content"][0]["text"]
            self.assertIn("InvalidEvent", text, text)
            self.assertNotIn("internal error", text, name)
        # every refusal is logged, and the failed open wrote nothing
        self.assertEqual(self.events_in(SHARED), [])
        self.assertEqual(self.events_in(self.acme), [])
        self.assertTrue(
            any(r["outcome"] == "refused" for r in self.call_log()), self.call_log()
        )


class VerificationFixTests(SharedFixture):
    """The four Low findings from the Verifier's report at pin 462c28b.

    F-M8-1 a duplicate entity name inherited the name-based write boundary;
    F-M8-2 an unknown id that equalled a configured name passed it;
    F-M8-3 a non-writer's shared attempt was logged against its own entity;
    F-M8-4 the door advertised a hardcoded `scope` enum.
    """

    def setUp(self):
        super().setUp()
        self.set_read_receipt(True, require_shared=True)

    # -- F-M8-1: one live entity per name ---------------------------------

    def test_a_second_live_entity_with_the_same_name_is_refused(self):
        with self.assertRaises(InvalidEvent) as caught:
            self.store.create_entity("acme", actor="admin")
        self.assertIn("already in use", str(caught.exception))
        self.assertIn("unique among live entities", str(caught.exception))
        # exactly one live acme, so exactly one entity inherits the boundary
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        try:
            rows = conn.execute(
                "SELECT entity FROM entities WHERE name = 'acme'"
            ).fetchall()
        finally:
            conn.close()
        self.assertEqual(rows, [(self.acme,)])

    def test_a_duplicate_shared_entity_name_is_refused_too(self):
        with self.assertRaises(InvalidEvent):
            self.store.create_entity(SHARED, actor="admin")
        # and the id-collision path still refuses on the primary key
        with self.assertRaises(Exception):
            self.store.create_entity(SHARED, actor="admin", entity_id=SHARED)

    def test_a_revoked_entity_frees_its_name(self):
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                "UPDATE entities SET revoked_at = ? WHERE entity = ?",
                ("2026-12-23T00:00:00Z", self.acme),
            )
            conn.commit()
        finally:
            conn.close()
        replacement = self.store.create_entity("acme", actor="admin")
        self.assertNotEqual(replacement, self.acme)

    # -- F-M8-2: an unknown id fails the boundary closed ------------------

    def test_an_unknown_id_equal_to_a_configured_name_is_refused(self):
        # a key cannot be minted for a missing entity (foreign key), so the
        # residual case is a fabricated context: it must still fail closed.
        self.assertIsNone(self.access._entity_name("acme"))
        ctx = KeyContext(
            key_id="k-forged",
            principal=self.actor,
            entity="acme",
            role="writer",
        )
        with self.assertRaises(AccessDenied) as caught:
            self.access._shared_write_entity(ctx, SHARED)
        self.assertIn("unknown or revoked", str(caught.exception))
        self.assertIn("acme", str(caught.exception))

    def test_a_revoked_writer_is_refused_the_shared_scope(self):
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                "UPDATE entities SET revoked_at = ? WHERE entity = ?",
                ("2026-12-23T00:00:00Z", self.acme),
            )
            conn.commit()
        finally:
            conn.close()
        ctx = KeyContext(
            key_id="k", principal=self.actor, entity=self.acme, role="writer"
        )
        with self.assertRaises(AccessDenied) as caught:
            self.access._shared_write_entity(ctx, SHARED)
        self.assertIn("unknown or revoked", str(caught.exception))

    def test_the_real_acme_writer_still_passes(self):
        self.read_shared(self.acme_secret)
        item = self.open_shared(self.acme_secret)
        self.assertEqual(len(self.events_in(SHARED)), 1, item)

    # -- F-M8-3: a shared attempt is logged against `all` -----------------

    def test_a_reader_shared_attempt_is_logged_against_all(self):
        self.read_shared(self.reader_secret)
        with self.assertRaises(AccessDenied):
            self.open_shared(self.reader_secret)
        refusal = [r for r in self.call_log() if r["outcome"] == "refused"][-1]
        self.assertEqual(refusal["entity"], SHARED)
        self.assertEqual(self.events_in(SHARED), [])

    def test_a_coordinator_shared_attempt_is_logged_against_all(self):
        self.read_shared(self.coord_secret)
        with self.assertRaises(AccessDenied):
            self.open_shared(self.coord_secret)
        refusal = [r for r in self.call_log() if r["outcome"] == "refused"][-1]
        self.assertEqual(refusal["entity"], SHARED)

    def test_a_writer_shared_attempt_is_logged_against_all(self):
        # a writer's shared attempt that fails inside the store is still a
        # shared attempt: the refusal belongs to `all`
        self.read_shared(self.acme_secret)
        with self.assertRaises(UnknownItem):
            self.access.close(
                self.ctx(self.acme_secret), "item_missing", 1, scope=SHARED
            )
        refusal = [r for r in self.call_log() if r["outcome"] == "refused"][-1]
        self.assertEqual(refusal["entity"], SHARED)

    def test_a_bogus_scope_is_logged_against_the_caller(self):
        with self.assertRaises(InvalidEvent):
            self.access.open_item(
                self.ctx(self.acme_secret),
                {"label": "x", "owner": self.actor},
                scope="alpha",
            )
        refusal = [r for r in self.call_log() if r["outcome"] == "refused"][-1]
        self.assertEqual(refusal["entity"], self.acme)
        self.assertEqual(self.events_in(SHARED), [])

    # -- F-M8-4: the door advertises the configured name ------------------

    def test_the_schema_enum_follows_the_configured_shared_name(self):
        defs = tool_defs_for("fleet-rules")
        for tool in defs:
            props = tool["inputSchema"]["properties"]
            if tool["name"] in SCOPE_TOOLS:
                self.assertEqual(props["scope"]["enum"], ["fleet-rules"], tool["name"])
        # the shipped default is untouched by a rename
        default = next(t for t in TOOL_DEFS if t["name"] == "list_open")
        self.assertEqual(default["inputSchema"]["properties"]["scope"]["enum"], ["all"])

    def test_a_renamed_scope_is_advertised_and_accepted(self):
        self.store.config = replace(self.store.config, shared_scope_name="fleet-rules")
        app = McpApplication(self.access)
        listed = app.handle(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            {"Authorization": f"Bearer {self.acme_secret}"},
        )
        tools = {t["name"]: t for t in listed["result"]["tools"]}
        self.assertEqual(
            tools["list_open"]["inputSchema"]["properties"]["scope"]["enum"],
            ["fleet-rules"],
        )
        # the access layer, not the schema, is the authority: the configured
        # name works and the old default is now the bogus value
        self.access.list_open_page(self.ctx(self.acme_secret), scope="fleet-rules")
        with self.assertRaises(InvalidEvent):
            self.access.list_open_page(self.ctx(self.acme_secret), scope="all")


class SharedReadTests(SharedFixture):
    def test_a_shared_read_is_logged_against_all_not_the_callers_entity(self):
        self.read_shared(self.alpha_secret)
        rows = self.call_log(tool="list_open")
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["entity"], SHARED)
        self.assertEqual(rows[0]["outcome"], "ok")
        self.assertNotEqual(rows[0]["entity"], self.alpha)

    def test_an_own_read_is_still_logged_against_the_own_entity(self):
        self.read_own(self.acme_secret)
        self.assertEqual(self.call_log(tool="list_open")[0]["entity"], self.acme)

    def test_every_role_can_read_the_shared_entity(self):
        for secret in (
            self.acme_secret,
            self.alpha_secret,
            self.reader_secret,
            self.coord_secret,
        ):
            page = self.read_shared(secret)
            self.assertEqual(page["items"], [])
            self.assertIsNone(page["next_cursor"])

    def test_a_shared_item_is_readable_by_get_scope_all(self):
        # a shared item, opened by a acme writer with a receipt
        self.set_read_receipt(True, require_shared=True)
        self.read_shared(self.acme_secret)
        self.read_own(self.acme_secret)
        event = self.access.open_item(
            self.ctx(self.acme_secret),
            {"label": "credit-reporting", "owner": self.actor},
            scope=SHARED,
        )
        self.assertEqual(event["item"][:4], "itm_")
        page = self.access.get_page(
            self.ctx(self.alpha_secret), event["item"], scope=SHARED
        )
        self.assertIsNotNone(page["item"])
        self.assertEqual(page["item"]["label"], "credit-reporting")
        self.assertEqual(self.call_log(tool="get")[-1]["entity"], SHARED)

    def test_a_shared_get_by_the_coordinator_is_the_public_view(self):
        self.set_read_receipt(True, require_shared=True)
        self.read_shared(self.acme_secret)
        self.read_own(self.acme_secret)
        event = self.access.open_item(
            self.ctx(self.acme_secret),
            {"label": "credit-reporting", "owner": self.actor, "title": "secret"},
            scope=SHARED,
        )
        page = self.access.get_page(
            self.ctx(self.coord_secret), event["item"], scope=SHARED
        )
        self.assertEqual(
            sorted(page["item"]), ["due", "item", "label", "owner", "status"]
        )
        self.assertNotIn("title", page["item"])
        self.assertEqual(page["events"], [])

    def test_a_no_key_call_cannot_read_the_shared_entity(self):
        app = McpApplication(self.access)
        response = app.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "list_open", "arguments": {"scope": SHARED}},
            },
            {},
        )
        result = response["result"]
        self.assertTrue(result["isError"])
        self.assertIn("missing key", result["content"][0]["text"])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM call_log")[0]["COUNT(*)"], 1)


class SharedWriteTests(SharedFixture):
    def setUp(self):
        super().setUp()
        self.set_read_receipt(True, require_shared=True)

    def test_an_acme_writer_writes_all_with_one_shared_read(self):
        # one shared read satisfies both the shared and the own-entity receipt
        self.read_shared(self.acme_secret)
        event = self.open_shared(self.acme_secret)
        self.assertEqual(event["type"], "item.opened")
        self.assertEqual(len(self.events_in(SHARED)), 1)
        self.assertEqual(self.events_in(SHARED)[0]["actor"], self.actor)
        # logged against `all`, not the writer's own entity
        self.assertEqual(self.call_log(tool="open")[-1]["entity"], SHARED)

    def test_a_alpha_writer_is_refused_a_shared_write(self):
        self.read_shared(self.alpha_secret)
        self.read_own(self.alpha_secret)
        with self.assertRaises(AccessDenied) as caught:
            self.open_shared(self.alpha_secret, owner=self.alpha_agent)
        self.assertIn("may not write the shared scope", str(caught.exception))
        self.assertEqual(self.events_in(SHARED), [], "a Alpha write entered all")
        refusal = [r for r in self.call_log() if r["outcome"] == "refused"][-1]
        self.assertEqual(refusal["tool"], "open")
        self.assertEqual(refusal["entity"], SHARED)
        self.assertIn("AccessDenied", refusal["reason"])

    def test_a_beta_writer_is_refused_a_shared_write(self):
        self.read_shared(self.beta_secret)
        self.read_own(self.beta_secret)
        with self.assertRaises(AccessDenied) as caught:
            self.open_shared(self.beta_secret, owner=self.beta_agent)
        self.assertIn("may not write the shared scope", str(caught.exception))
        self.assertEqual(self.events_in(SHARED), [])
        refusal = [r for r in self.call_log() if r["outcome"] == "refused"][-1]
        self.assertEqual(refusal["entity"], SHARED)

    def test_a_reader_is_refused_a_shared_write(self):
        with self.assertRaises(AccessDenied) as caught:
            self.open_shared(self.reader_secret)
        self.assertIn("may not write", str(caught.exception))
        self.assertEqual(self.events_in(SHARED), [])

    def test_a_no_shared_read_is_refused_even_with_an_own_read(self):
        self.read_own(self.acme_secret)
        with self.assertRaises(ReadReceiptRequired) as caught:
            self.open_shared(self.acme_secret)
        self.assertIn("scope='all'", str(caught.exception))
        self.assertEqual(self.events_in(SHARED), [])

    def test_a_shared_read_with_no_own_entity_read_is_refused(self):
        self.read_shared(self.acme_secret)
        with self.assertRaises(ReadReceiptRequired) as caught:
            self.access.open_item(
                self.ctx(self.acme_secret),
                {"label": "own", "owner": self.actor},
            )
        self.assertIn("read first, then write", str(caught.exception))
        self.assertIn(self.acme, str(caught.exception))
        self.assertEqual(self.events_in(self.acme), [])

    def test_both_reads_pass_an_own_entity_write(self):
        self.read_shared(self.acme_secret)
        self.read_own(self.acme_secret)
        event = self.access.open_item(
            self.ctx(self.acme_secret), {"label": "own", "owner": self.actor}
        )
        self.assertEqual(event["type"], "item.opened")
        self.assertEqual(self.call_log(tool="open")[-1]["entity"], self.acme)

    def test_a_shared_list_items_read_can_satisfy_the_receipt(self):
        # `list_items scope=all` is logged against `all` like `list_open`, so it
        # satisfies the M8 shared receipt too (Alpha Writer's M7 feedback).
        self.set_read_receipt(True, require_shared=True)
        ctx = self.ctx(self.acme_secret)
        shared = self.access.list_items_page(ctx, scope=SHARED)
        self.assertEqual(shared["items"], [])
        self.access.list_items_page(ctx)
        event = self.access.open_item(
            ctx, {"label": "own", "owner": self.actor}
        )
        self.assertEqual(event["type"], "item.opened")

    def test_require_shared_can_be_switched_off(self):
        self.set_read_receipt(True, require_shared=False)
        self.read_own(self.acme_secret)
        event = self.access.open_item(
            self.ctx(self.acme_secret), {"label": "own", "owner": self.actor}
        )
        self.assertEqual(event["type"], "item.opened")

    def test_a_shared_transition_and_close_use_the_all_item_version(self):
        self.read_shared(self.acme_secret)
        opened = self.open_shared(self.acme_secret)
        item = self.store.get_item_in(SHARED, opened["item"])
        self.assertIsNotNone(item)
        moved = self.access.transition(
            self.ctx(self.acme_secret),
            opened["item"],
            "item.owner_set",
            {"owner": self.reader},
            item["version_token"],
            scope=SHARED,
        )
        self.assertEqual(moved["type"], "item.owner_set")
        current = self.store.get_item_in(SHARED, opened["item"])
        closed = self.access.close(
            self.ctx(self.acme_secret),
            opened["item"],
            current["version_token"],
            scope=SHARED,
        )
        self.assertEqual(closed["type"], "item.closed")
        self.assertEqual(self.call_log(tool="close")[-1]["entity"], SHARED)

    def test_a_shared_batch_verify_targets_all(self):
        self.read_shared(self.acme_secret)
        opened = self.open_shared(self.acme_secret)
        item = self.store.get_item_in(SHARED, opened["item"])
        event = self.access.batch_verify(
            self.ctx(self.acme_secret),
            [{"item": opened["item"], "expected_version": item["version_token"]}],
            scope=SHARED,
        )
        self.assertEqual(event["type"], "item.verified")
        self.assertEqual(self.call_log(tool="batch_verify")[-1]["entity"], SHARED)

    def test_the_coordinator_cannot_write_all(self):
        self.read_shared(self.coord_secret)
        with self.assertRaises(AccessDenied) as caught:
            self.open_shared(self.coord_secret, owner=self.actor)
        self.assertIn("may not write", str(caught.exception))
        self.assertEqual(self.events_in(SHARED), [])

    def test_a_bogus_scope_on_a_write_fails_closed(self):
        self.read_shared(self.acme_secret)
        with self.assertRaises(InvalidEvent) as caught:
            self.access.open_item(
                self.ctx(self.acme_secret),
                {"label": "x", "owner": self.actor},
                scope="alpha",
            )
        self.assertIn("scope must be", str(caught.exception))
        self.assertEqual(self.events_in(SHARED), [])
        # the refusal is logged against the caller's own entity: the target was
        # never resolved, so there is nothing shared to attribute it to.
        refusal = [r for r in self.call_log() if r["outcome"] == "refused"][-1]
        self.assertEqual(refusal["entity"], self.acme)
        self.assertIn("InvalidEvent", refusal["reason"])

    def test_the_shared_chain_verifies_after_a_write(self):
        self.read_shared(self.acme_secret)
        self.open_shared(self.acme_secret)
        report = self.store.verify_chain(SHARED)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["checked"], 1)


class SharedWriteWithoutReceiptTests(SharedFixture):
    """With the receipt off, the scope boundary still holds on its own."""

    def test_scope_all_write_without_any_receipt_passes_for_acme(self):
        event = self.access.open_item(
            self.ctx(self.acme_secret),
            {"label": "rule", "owner": self.actor},
            scope=SHARED,
        )
        self.assertEqual(event["type"], "item.opened")

    def test_scope_all_still_refused_for_alpha_without_receipt(self):
        with self.assertRaises(AccessDenied):
            self.access.open_item(
                self.ctx(self.alpha_secret),
                {"label": "rule", "owner": self.alpha_agent},
                scope=SHARED,
            )
        self.assertEqual(self.events_in(SHARED), [])


class SharedWriteWithM7OnlyTests(SharedFixture):
    """M7 applies to a shared write too when M8's ``require_shared`` is off."""

    def test_a_shared_write_needs_an_all_read_when_only_m7_is_on(self):
        self.set_read_receipt(True, require_shared=False)
        ctx = self.ctx(self.acme_secret)
        with self.assertRaises(ReadReceiptRequired) as caught:
            self.access.open_item(
                ctx, {"label": "rule", "owner": self.actor}, scope=SHARED
            )
        self.assertIn(SHARED, str(caught.exception))
        self.assertEqual(self.events_in(SHARED), [])
        # the same-entity (all) read satisfies M7 with the shared rule off
        self.access.list_open_page(ctx, scope=SHARED)
        event = self.access.open_item(
            ctx, {"label": "rule", "owner": self.actor}, scope=SHARED
        )
        self.assertEqual(event["type"], "item.opened")
        self.assertEqual(len(self.events_in(SHARED)), 1)


if __name__ == "__main__":
    unittest.main()
