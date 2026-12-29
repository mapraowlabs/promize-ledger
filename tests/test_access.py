import json
import sqlite3
import unittest

from ledger.access import PUBLIC_FIELDS, AccessLayer
from ledger.errors import (
    AccessDenied,
    AuthError,
    InvalidEvent,
    OwnerNotMember,
    StaleWrite,
    UnknownItem,
)
from ledger.ids import utcnow_iso

from .util import StoreTestCase


class AccessTestCase(StoreTestCase):
    def setUp(self):
        super().setUp()
        self.access = AccessLayer(self.store)

        # writer for entity A
        self.access.grant_role(self.actor, self.entity, "writer", actor="admin")
        self.writer_key, self.writer_secret = self.access.mint_key(
            self.actor, self.entity, "writer", actor="admin"
        )
        # reader for entity A
        self.reader = self.access.create_principal("Reader", "agent", actor="admin")
        self.access.grant_role(self.reader, self.entity, "reader", actor="admin")
        self.reader_key, self.reader_secret = self.access.mint_key(
            self.reader, self.entity, "reader", actor="admin"
        )
        # coordinator (global, read-only)
        self.coord = self.access.create_principal("Coord", "agent", actor="admin")
        self.coord_key, self.coord_secret = self.access.mint_key(
            self.coord, None, "coordinator", actor="admin"
        )
        # writer for entity B
        self.actor_b = self.access.create_principal("Agent B", "agent", actor="admin")
        self.access.grant_role(self.actor_b, self.entity_b, "writer", actor="admin")
        self.b_key, self.b_secret = self.access.mint_key(
            self.actor_b, self.entity_b, "writer", actor="admin"
        )

    def ctx(self, secret):
        return self.access.authenticate(secret)

    def mint_extra(self, **kwargs):
        return self.access.mint_key(
            self.actor, self.entity, "writer", actor="admin", **kwargs
        )


class AuthenticationTests(AccessTestCase):
    def test_authenticate_binds_principal_entity_role(self):
        c = self.ctx(self.writer_secret)
        self.assertEqual(c.key_id, self.writer_key)
        self.assertEqual(c.principal, self.actor)
        self.assertEqual(c.entity, self.entity)
        self.assertEqual(c.role, "writer")

        coord = self.ctx(self.coord_secret)
        self.assertIsNone(coord.entity)
        self.assertEqual(coord.role, "coordinator")

    def test_wrong_or_malformed_secrets_refused(self):
        for bad in ("pzk.key_x.bad", "nonsense", "", "pzk.a.b.c", None, 123):
            with self.subTest(secret=bad):
                with self.assertRaises(AuthError):
                    self.access.authenticate(bad)

    def test_secret_is_hashed_and_never_stored_or_logged(self):
        stored = self.raw_query(
            "SELECT secret_hash FROM keys WHERE key_id = ?", (self.writer_key,)
        )[0][0]
        self.assertTrue(stored.startswith("scrypt$"))
        self.assertNotIn(self.writer_secret, stored)

        token = self.writer_secret.split(".", 2)[2]
        for table in ("admin_audit", "call_log"):
            blob = json.dumps(self.raw_query(f"SELECT * FROM {table}"), default=str)
            self.assertNotIn(self.writer_secret, blob)
            self.assertNotIn(token, blob)

    def test_expired_key_refused(self):
        _key, secret = self.mint_extra(ttl_seconds=-5)
        with self.assertRaises(AuthError):
            self.access.authenticate(secret)

    def test_F6_forged_secret_does_not_log_a_victim_key_id(self):
        forged = f"pzk.{self.writer_key}.forged-token"
        with self.assertRaises(AuthError):
            self.access.authenticate(forged)
        callers = [
            row[0]
            for row in self.raw_query(
                "SELECT caller FROM call_log WHERE tool = 'authenticate'"
            )
        ]
        self.assertNotIn(self.writer_key, callers)

    def test_disabled_principal_refused(self):
        self.raw(
            "UPDATE principals SET disabled_at = ? WHERE principal = ?",
            (utcnow_iso(), self.actor),
        )
        with self.assertRaises(AuthError):
            self.access.authenticate(self.writer_secret)


class RotationTests(AccessTestCase):
    def test_rotation_grace_window(self):
        key, secret = self.mint_extra()
        new_key, new_secret = self.access.rotate_key(
            key, actor="admin", grace_seconds=3600
        )
        # both work inside the window
        self.assertEqual(self.ctx(secret).key_id, key)
        self.assertEqual(self.ctx(new_secret).key_id, new_key)
        # force the window closed
        self.raw(
            "UPDATE keys SET grace_until = ? WHERE key_id = ?",
            ("2000-01-01T00:00:00.000Z", key),
        )
        with self.assertRaises(AuthError):
            self.access.authenticate(secret)
        self.access.authenticate(new_secret)

    def test_rotation_with_zero_grace_refuses_old_at_once(self):
        key, secret = self.mint_extra()
        self.access.rotate_key(key, actor="admin", grace_seconds=0)
        with self.assertRaises(AuthError):
            self.access.authenticate(secret)

    def test_F7_rotating_a_revoked_key_is_refused(self):
        key, _secret = self.mint_extra()
        self.access.revoke_key(key, actor="admin", reason="compromise")
        with self.assertRaises(AuthError):
            self.access.rotate_key(key, actor="admin")

    def test_rotating_an_expired_key_is_refused(self):
        key, _secret = self.mint_extra(ttl_seconds=-1)
        with self.assertRaises(AuthError):
            self.access.rotate_key(key, actor="admin")

    def test_revocation_is_immediate_even_with_grace(self):
        key, secret = self.mint_extra()
        _new_key, new_secret = self.access.rotate_key(
            key, actor="admin", grace_seconds=3600
        )
        self.access.revoke_key(key, actor="admin", reason="compromise")
        with self.assertRaises(AuthError):
            self.access.authenticate(secret)
        # the replacement is unaffected
        self.access.authenticate(new_secret)


class PolicyTests(AccessTestCase):
    def test_entity_and_actor_in_data_are_ignored(self):
        ev = self.access.open_item(
            self.ctx(self.writer_secret),
            {"label": "L", "owner": self.actor, "entity": "ent_evil", "actor": "evil"},
        )
        self.assertEqual(ev["entity"], self.entity)
        self.assertEqual(ev["actor"], self.actor)
        self.assertNotIn("entity", ev["data"])
        self.assertNotIn("actor", ev["data"])

    def test_wrong_entity_read_returns_nothing(self):
        a = self.access.open_item(self.ctx(self.writer_secret), {"label": "L", "owner": self.actor})
        b_ctx = self.ctx(self.b_secret)
        self.assertIsNone(self.access.get(b_ctx, a["item"]))
        self.assertEqual(self.access.list_open(b_ctx), [])

    def test_reader_reads_own_entity(self):
        a = self.access.open_item(self.ctx(self.writer_secret), {"label": "L", "owner": self.actor})
        self.assertIsNotNone(self.access.get(self.ctx(self.reader_secret), a["item"]))

    def test_reader_cannot_write_and_refusal_is_logged(self):
        before = self.store.count_events()
        with self.assertRaises(AccessDenied):
            self.access.open_item(
                self.ctx(self.reader_secret), {"label": "L", "owner": self.actor}
            )
        self.assertEqual(self.store.count_events(), before)
        row = self.raw_query(
            "SELECT outcome, reason FROM call_log WHERE tool = 'open' "
            "ORDER BY rowid DESC LIMIT 1"
        )[0]
        self.assertEqual(row[0], "refused")
        self.assertIn("AccessDenied", row[1])

    def test_wrong_entity_write_refused(self):
        a = self.access.open_item(self.ctx(self.writer_secret), {"label": "L", "owner": self.actor})
        before = self.store.count_events()
        with self.assertRaises(UnknownItem):
            self.access.close(self.ctx(self.b_secret), a["item"], expected_version="ver_x")
        self.assertEqual(self.store.count_events(), before)

    def test_coordinator_reads_across_entities_nonsensitive(self):
        self.access.open_item(
            self.ctx(self.writer_secret),
            {"label": "A-label", "title": "SECRET-A", "owner": self.actor, "due": "2026-01-01"},
        )
        self.access.open_item(
            self.ctx(self.b_secret),
            {"label": "B-label", "title": "SECRET-B", "owner": self.actor_b, "due": "2026-01-02"},
        )
        rows = self.access.list_open(self.ctx(self.coord_secret))
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual(set(row), set(PUBLIC_FIELDS))
        text = json.dumps(rows)
        self.assertNotIn("SECRET", text)
        self.assertNotIn("title", text)

    def test_coordinator_get_is_nonsensitive(self):
        a = self.access.open_item(
            self.ctx(self.writer_secret),
            {"label": "A-label", "title": "SECRET-A", "owner": self.actor},
        )
        row = self.access.get(self.ctx(self.coord_secret), a["item"])
        self.assertEqual(set(row), set(PUBLIC_FIELDS))

    def test_coordinator_cannot_write(self):
        with self.assertRaises(AccessDenied):
            self.access.open_item(self.ctx(self.coord_secret), {"label": "L", "owner": self.actor})

    def test_verify_chain_is_entity_scoped(self):
        self.access.open_item(self.ctx(self.writer_secret), {"label": "L", "owner": self.actor})
        self.access.open_item(self.ctx(self.b_secret), {"label": "L", "owner": self.actor_b})
        self.assertEqual(self.access.verify_chain(self.ctx(self.writer_secret))["checked"], 1)
        self.assertEqual(self.access.verify_chain(self.ctx(self.coord_secret))["checked"], 2)

    def test_whoami(self):
        who = self.access.whoami(self.ctx(self.coord_secret))
        self.assertEqual(who["role"], "coordinator")
        self.assertIsNone(who["entity"])
        self.assertEqual(who["principal"], self.coord)

    def test_negative_limit_is_refused(self):
        c = self.ctx(self.writer_secret)
        with self.assertRaises(InvalidEvent):
            self.access.list_open(c, limit=-1)
        ev = self.access.open_item(c, {"label": "L", "owner": self.actor})
        with self.assertRaises(InvalidEvent):
            self.access.get_page(c, ev["item"], limit=-1)

    def test_coordinator_grant_is_audited(self):
        self.access.grant_role(self.coord, None, "coordinator", actor="admin")
        rows = self.raw_query(
            "SELECT scope, detail FROM admin_audit WHERE action = 'member.grant' "
            "AND detail LIKE '%coordinator%'"
        )
        self.assertTrue(rows)
        self.assertIsNone(rows[0][0])


class KeyAdminTests(AccessTestCase):
    def test_mint_requires_membership(self):
        stranger = self.access.create_principal("Stranger", "agent", actor="admin")
        with self.assertRaises(InvalidEvent):
            self.access.mint_key(stranger, self.entity, "writer", actor="admin")

    def test_coordinator_key_must_be_global(self):
        with self.assertRaises(InvalidEvent):
            self.access.mint_key(self.coord, self.entity, "coordinator", actor="admin")

    def test_admin_audit_records_actions_and_is_append_only(self):
        key, _secret = self.mint_extra()
        self.access.rotate_key(key, actor="admin", grace_seconds=60)
        self.access.revoke_key(key, actor="admin", reason="test")
        actions = {row[0] for row in self.raw_query("SELECT action FROM admin_audit")}
        for action in ("key.mint", "key.rotate", "key.revoke", "member.grant"):
            self.assertIn(action, actions)
        with self.assertRaises(sqlite3.DatabaseError):
            self.raw("UPDATE admin_audit SET action = 'x'")
        with self.assertRaises(sqlite3.DatabaseError):
            self.raw("DELETE FROM admin_audit")

    def test_list_keys_returns_metadata_only(self):
        keys = self.access.list_keys()
        self.assertTrue(keys)
        for row in keys:
            self.assertNotIn("secret_hash", row)
            self.assertNotIn("secret", row)


class CallLogTests(AccessTestCase):
    def test_reads_and_writes_are_logged(self):
        c = self.ctx(self.writer_secret)
        self.access.open_item(
            c, {"label": "L", "owner": self.actor}, purpose="seed", routine_run="run-1"
        )
        self.access.list_open(c, purpose="briefing", routine_run="run-2")
        row = self.raw_query(
            "SELECT caller, principal, entity, routine_run, tool, purpose, "
            "result_count, outcome FROM call_log "
            "WHERE tool = 'list_open' AND routine_run = 'run-2'"
        )[0]
        self.assertEqual(row[0], self.writer_key)
        self.assertEqual(row[1], self.actor)
        self.assertEqual(row[2], self.entity)
        self.assertEqual(row[3], "run-2")
        self.assertEqual(row[4], "list_open")
        self.assertEqual(row[5], "briefing")
        self.assertEqual(row[6], 1)
        self.assertEqual(row[7], "ok")

    def test_refused_stale_write_is_logged_and_writes_nothing(self):
        c = self.ctx(self.writer_secret)
        ev = self.access.open_item(c, {"label": "L", "owner": self.actor})
        before = self.store.count_events()
        with self.assertRaises(StaleWrite):
            self.access.close(c, ev["item"], expected_version="ver_guessed")
        self.assertEqual(self.store.count_events(), before)
        row = self.raw_query(
            "SELECT outcome, reason FROM call_log WHERE tool = 'close' "
            "ORDER BY rowid DESC LIMIT 1"
        )[0]
        self.assertEqual(row[0], "refused")
        self.assertIn("StaleWrite", row[1])

    def test_successful_close_and_batch_verify(self):
        c = self.ctx(self.writer_secret)
        a = self.access.open_item(c, {"label": "A", "owner": self.actor})
        b = self.access.open_item(c, {"label": "B", "owner": self.actor})
        closed = self.access.close(
            c, a["item"], self.store.item_version(a["item"]), reason="done"
        )
        self.assertEqual(closed["type"], "item.closed")
        self.assertEqual(self.store.get_item(a["item"])["status"], "closed")

        ev = self.access.batch_verify(
            c,
            [
                {"item": b["item"], "expected_version": self.store.item_version(b["item"])}
            ],
            reason="briefing",
        )
        self.assertEqual(ev["data"]["count"], 1)

    def test_transition_wrong_type_refused(self):
        c = self.ctx(self.writer_secret)
        ev = self.access.open_item(c, {"label": "L", "owner": self.actor})
        with self.assertRaises(InvalidEvent):
            self.access.transition(
                c, ev["item"], "item.opened", {}, self.store.item_version(ev["item"])
            )
        with self.assertRaises(InvalidEvent):
            self.access.transition(
                c, ev["item"], "item.verified", {}, self.store.item_version(ev["item"])
            )


class OwnerPolicyTests(AccessTestCase):
    """An owner must be a known member of the item's entity (Part 3).

    Only writers and readers of the item's entity may own its items; a writer of
    that entity may reassign to another member. An unknown, ambiguous, disabled
    or foreign owner is refused with the stable ``OwnerNotMember`` error.
    """

    def open(self, owner, secret=None):
        return self.access.open_item(
            self.ctx(secret or self.writer_secret), {"label": "L", "owner": owner}
        )

    def test_a_member_owner_is_accepted(self):
        ev = self.open(self.actor)
        self.assertEqual(ev["data"]["owner"], self.actor)
        self.assertEqual(self.store.get_item(ev["item"])["owner"], self.actor)

    def test_a_reader_member_may_own(self):
        ev = self.open(self.reader)
        self.assertEqual(ev["data"]["owner"], self.reader)

    def test_a_member_resolves_by_display_name(self):
        # the principal's display name is "Agent A"; it resolves to exactly one
        # live principal, so the gate accepts it. The owner is stored as given
        # (the existing free-string contract), and the gate resolved it.
        ev = self.open("Agent A")
        self.assertEqual(ev["data"]["owner"], "Agent A")
        self.assertEqual(self.store.get_item(ev["item"])["owner"], "Agent A")

    def test_a_member_name_resolves_case_insensitively(self):
        # owners are display names, so a different spelling of the same name
        # still resolves to the one live principal.
        ev = self.open("agent a")
        self.assertEqual(ev["data"]["owner"], "agent a")

    def test_an_unknown_owner_is_refused(self):
        with self.assertRaises(OwnerNotMember) as caught:
            self.open("nobody-at-all")
        self.assertIn("does not resolve", str(caught.exception))
        self.assertEqual(self.store.count_events(), 0)

    def test_a_foreign_owner_is_refused(self):
        with self.assertRaises(OwnerNotMember) as caught:
            self.open(self.actor_b)  # a writer, but in entity B
        self.assertIn("not a member", str(caught.exception))
        self.assertEqual(self.store.count_events(), 0)

    def test_an_ambiguous_name_is_refused(self):
        self.access.create_principal("Dup", "agent", actor="admin")
        duplicate = self.access.create_principal("Dup", "agent", actor="admin")
        self.access.grant_role(duplicate, self.entity, "writer", actor="admin")
        with self.assertRaises(OwnerNotMember):
            self.open("Dup")

    def test_owner_set_to_a_member_is_accepted(self):
        ev = self.open(self.actor)
        moved = self.access.transition(
            self.ctx(self.writer_secret),
            ev["item"],
            "item.owner_set",
            {"owner": self.reader},
            self.store.item_version(ev["item"]),
        )
        self.assertEqual(moved["data"]["owner"], self.reader)

    def test_owner_set_to_a_foreigner_is_refused(self):
        ev = self.open(self.actor)
        before = self.store.count_events()
        with self.assertRaises(OwnerNotMember):
            self.access.transition(
                self.ctx(self.writer_secret),
                ev["item"],
                "item.owner_set",
                {"owner": self.actor_b},
                self.store.item_version(ev["item"]),
            )
        self.assertEqual(self.store.count_events(), before)
        self.assertEqual(self.store.get_item(ev["item"])["owner"], self.actor)


if __name__ == "__main__":
    unittest.main()
