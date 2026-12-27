import sqlite3
import unittest

from ledger.errors import (
    ApprovalRequired,
    DuplicateItem,
    InvalidEvent,
    LedgerError,
    StaleHead,
    StaleWrite,
    UnknownEventType,
    UnknownItem,
)

from .util import StoreTestCase


class OpenAndProjectionTests(StoreTestCase):
    def test_open_creates_projection_and_seals_event(self):
        ev = self.open_item()
        self.assertEqual(ev["seq"], 1)
        self.assertEqual(ev["prev"], "")
        self.assertEqual(ev["v"], 1)
        self.assertTrue(ev["hash"].startswith("sha256:"))
        item = self.store.get_item(ev["item"])
        self.assertEqual(item["status"], "open")
        self.assertEqual(item["rev"], 1)
        self.assertEqual(item["owner"], self.actor)
        self.assertEqual(item["title"], "Contractor invoice")
        self.assertEqual(item["last_seq"], ev["seq"])
        self.assertEqual(item["last_hash"], ev["hash"])

    def test_list_open_filters_by_status(self):
        a = self.open_item()
        self.open_item()
        self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.closed",
            item=a["item"],
            data={"reason": "done"},
            expected_version=self.store.item_version(a["item"]),
        )
        open_items = self.store.list_items(self.entity, status="open")
        self.assertEqual(len(open_items), 1)

    def test_wrong_entity_item_is_refused(self):
        a = self.open_item()
        with self.assertRaises(UnknownItem):
            self.store.append_event(
                entity=self.entity_b,
                actor=self.actor,
                type="item.closed",
                item=a["item"],
                data={},
                expected_version=self.store.item_version(a["item"]),
            )


class ChainTests(StoreTestCase):
    def test_chain_is_per_entity(self):
        a = self.open_item()
        b = self.store.append_event(
            entity=self.entity_b,
            actor=self.actor,
            type="item.opened",
            data={"label": "L", "owner": self.actor},
        )
        self.assertEqual(a["prev"], "")
        self.assertEqual(b["prev"], "")

        v = self.store.item_version(a["item"])
        c = self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.owner_set",
            item=a["item"],
            data={"owner": "prn_someone"},
            expected_version=v,
        )
        self.assertEqual(c["prev"], a["hash"])
        self.assertEqual(self.store.chain_head(self.entity), c["hash"])
        self.assertEqual(self.store.chain_head(self.entity_b), b["hash"])

    def test_verify_chain_passes_and_detects_tamper(self):
        a = self.open_item()
        self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.closed",
            item=a["item"],
            data={"reason": "done"},
            expected_version=self.store.item_version(a["item"]),
        )
        report = self.store.verify_chain()
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["checked"], 2)

        # Simulate a same-OS-user process rewriting the file: drop the guard,
        # change a row, then verify.
        self.raw("DROP TRIGGER events_no_update")
        self.raw(
            "UPDATE events SET data = ? WHERE seq = ?",
            ('{"label":"Tampered","owner":"x"}', a["seq"]),
        )
        report = self.store.verify_chain()
        self.assertFalse(report["ok"])
        self.assertEqual(report["problems"][0]["problem"], "hash mismatch")

    def test_genesis_fork_is_refused(self):
        self.open_item()
        with self.assertRaises(sqlite3.DatabaseError):
            self.raw(
                "INSERT INTO events"
                "(seq, id, at, v, entity, item, actor, type, data, prev, hash) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    99,
                    "evt_fork",
                    "2026-01-01T00:00:00.000Z",
                    1,
                    self.entity,
                    "itm_fork",
                    self.actor,
                    "item.opened",
                    "{}",
                    "",
                    "sha256:forged",
                ),
            )

    def test_forged_prev_is_refused_by_db_guard(self):
        self.open_item()
        with self.assertRaises(sqlite3.DatabaseError):
            self.raw(
                "INSERT INTO events"
                "(seq, id, at, v, entity, item, actor, type, data, prev, hash) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    99,
                    "evt_forged",
                    "2026-01-01T00:00:00.000Z",
                    1,
                    self.entity,
                    "itm_x",
                    self.actor,
                    "item.opened",
                    "{}",
                    "sha256:forged",
                    "sha256:forged",
                ),
            )

    def test_unique_prev_guard_rejects_a_fork(self):
        # With the trigger dropped, the UNIQUE(entity, prev) index still stops
        # two rows sharing a chain link (defence in depth).
        self.raw("DROP TRIGGER events_chain_guard")
        insert = (
            "INSERT INTO events"
            "(seq, id, at, v, entity, item, actor, type, data, prev, hash) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        )
        self.raw(
            insert,
            (
                1,
                "evt_a",
                "2026-01-01T00:00:00.000Z",
                1,
                self.entity,
                "itm_a",
                self.actor,
                "item.opened",
                "{}",
                "sha256:shared",
                "sha256:a",
            ),
        )
        with self.assertRaises(sqlite3.DatabaseError):
            self.raw(
                insert,
                (
                    2,
                    "evt_b",
                    "2026-01-01T00:00:00.000Z",
                    1,
                    self.entity,
                    "itm_b",
                    self.actor,
                    "item.opened",
                    "{}",
                    "sha256:shared",
                    "sha256:b",
                ),
            )

    def test_tail_truncation_is_an_honest_limitation(self):
        a = self.open_item()
        self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.closed",
            item=a["item"],
            data={"reason": "done"},
            expected_version=self.store.item_version(a["item"]),
        )
        self.raw("DROP TRIGGER events_no_delete")
        self.raw("DELETE FROM events WHERE seq = (SELECT MAX(seq) FROM events)")
        # The remaining chain is still internally consistent; only the off-box
        # anchor can catch a truncation (documented, not a bug).
        self.assertTrue(self.store.verify_chain()["ok"])

    def test_stale_head_refused(self):
        self.open_item()
        with self.assertRaises(StaleHead):
            self.store.append_event(
                entity=self.entity,
                actor=self.actor,
                type="item.opened",
                data={"label": "L", "owner": self.actor},
                expected_head="sha256:deadbeef",
            )


class AppendOnlyTests(StoreTestCase):
    def test_events_refuse_edit_and_delete(self):
        ev = self.open_item()
        with self.assertRaises(sqlite3.DatabaseError):
            self.raw("UPDATE events SET data = '{}' WHERE seq = ?", (ev["seq"],))
        with self.assertRaises(sqlite3.DatabaseError):
            self.raw("DELETE FROM events WHERE seq = ?", (ev["seq"],))

    def test_event_items_refuse_edit_and_delete(self):
        a = self.open_item()
        b = self.open_item()
        ev = self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.verified",
            data={"reason": "briefing"},
            batch_items=[
                {"item": a["item"], "expected_version": self.store.item_version(a["item"])},
                {"item": b["item"], "expected_version": self.store.item_version(b["item"])},
            ],
        )
        with self.assertRaises(sqlite3.DatabaseError):
            self.raw("UPDATE event_items SET item_id = 'x' WHERE event_id = ?", (ev["id"],))
        with self.assertRaises(sqlite3.DatabaseError):
            self.raw("DELETE FROM event_items WHERE event_id = ?", (ev["id"],))

    def test_audit_tables_refuse_edit_and_delete(self):
        with self.assertRaises(sqlite3.DatabaseError):
            self.raw("UPDATE admin_audit SET action = 'x'")
        with self.assertRaises(sqlite3.DatabaseError):
            self.raw("DELETE FROM admin_audit")


class ProjectionTests(StoreTestCase):
    def test_rebuild_reproduces_projection(self):
        a = self.open_item()
        b = self.open_item()
        self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.blocked",
            item=a["item"],
            data={"reason": "waiting"},
            expected_version=self.store.item_version(a["item"]),
        )
        self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.owner_set",
            item=b["item"],
            data={"owner": "prn_z"},
            expected_version=self.store.item_version(b["item"]),
        )
        before = self.store.list_items(self.entity)
        self.store.rebuild_projection(self.entity)
        after = self.store.list_items(self.entity)
        self.assertEqual(before, after)
        self.assertTrue(self.store.verify_projection()["ok"])

    def test_verify_projection_detects_drift(self):
        a = self.open_item()
        self.raw("UPDATE items SET rev = 99 WHERE item = ?", (a["item"],))
        self.assertFalse(self.store.verify_projection()["ok"])
        self.store.rebuild_projection()
        self.assertTrue(self.store.verify_projection()["ok"])


class StaleWriteTests(StoreTestCase):
    def test_token_is_opaque_and_changes(self):
        a = self.open_item()
        token = self.store.item_version(a["item"])
        self.assertRegex(token, r"^ver_[0-9a-f]{64}$")
        self.assertNotEqual(token, str(self.store.item_rev(a["item"])))

        self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.owner_set",
            item=a["item"],
            data={"owner": "prn_2"},
            expected_version=token,
        )
        self.assertNotEqual(self.store.item_version(a["item"]), token)

    def test_guessed_token_is_refused(self):
        a = self.open_item()
        for guess in ("1", "ver_1", "ver_sha256:deadbeef", ""):
            with self.subTest(guess=guess):
                with self.assertRaises(StaleWrite):
                    self.store.append_event(
                        entity=self.entity,
                        actor=self.actor,
                        type="item.closed",
                        item=a["item"],
                        data={},
                        expected_version=guess,
                    )

    def test_write_without_token_refused(self):
        a = self.open_item()
        with self.assertRaises(StaleWrite):
            self.store.append_event(
                entity=self.entity,
                actor=self.actor,
                type="item.closed",
                item=a["item"],
                data={},
            )

    def test_token_is_bound_to_item(self):
        a = self.open_item()
        b = self.open_item()
        with self.assertRaises(StaleWrite):
            self.store.append_event(
                entity=self.entity,
                actor=self.actor,
                type="item.closed",
                item=b["item"],
                data={},
                expected_version=self.store.item_version(a["item"]),
            )

    def test_stale_token_is_refused(self):
        a = self.open_item()
        stale = self.store.item_version(a["item"])
        self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.owner_set",
            item=a["item"],
            data={"owner": "prn_2"},
            expected_version=stale,
        )
        with self.assertRaises(StaleWrite):
            self.store.append_event(
                entity=self.entity,
                actor=self.actor,
                type="item.owner_set",
                item=a["item"],
                data={"owner": "prn_3"},
                expected_version=stale,
            )


class IdempotencyTests(StoreTestCase):
    def test_caller_idempotency_key(self):
        e1 = self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.opened",
            data={"label": "L", "owner": self.actor},
            idem="req-1",
        )
        e2 = self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.opened",
            data={"label": "L", "owner": self.actor},
            idem="req-1",
        )
        self.assertEqual(e1["id"], e2["id"])
        self.assertNotIn("deduped", e1)
        self.assertTrue(e2.get("deduped"), "a no-op retry was not marked")
        self.assertEqual(self.store.count_events(), 1)

    def test_open_is_unique_on_source(self):
        e1 = self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.opened",
            data={"label": "L", "owner": self.actor},
            source="mail:msg-1",
        )
        e2 = self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.opened",
            data={"label": "L2", "owner": self.actor},
            source="mail:msg-1",
        )
        self.assertEqual(e1["id"], e2["id"])
        self.assertEqual(e1["item"], e2["item"])
        self.assertNotIn("deduped", e1)
        self.assertTrue(e2.get("deduped"), "a deduped open was not marked")
        self.assertEqual(self.store.count_events(), 1)

    def test_close_is_idempotent(self):
        a = self.open_item()
        c1 = self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.closed",
            item=a["item"],
            data={"reason": "done"},
            expected_version=self.store.item_version(a["item"]),
        )
        c2 = self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.closed",
            item=a["item"],
            data={"reason": "done again"},
        )
        self.assertEqual(c1["id"], c2["id"])
        self.assertNotIn("deduped", c1)
        self.assertTrue(c2.get("deduped"), "an idempotent close was not marked")
        self.assertEqual(self.store.get_item(a["item"])["status"], "closed")
        events = self.store.list_events(self.entity, item=a["item"])
        self.assertEqual(sum(1 for e in events if e["type"] == "item.closed"), 1)


class BatchTests(StoreTestCase):
    def test_batch_verify_is_one_event_and_fans_out(self):
        a = self.open_item()
        b = self.open_item()
        ev = self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.verified",
            data={"reason": "briefing", "at": "2026-12-22T00:00:00Z"},
            batch_items=[
                {"item": a["item"], "expected_version": self.store.item_version(a["item"])},
                {"item": b["item"], "expected_version": self.store.item_version(b["item"])},
            ],
        )
        self.assertIsNone(ev["item"])
        self.assertEqual(ev["data"]["count"], 2)
        self.assertEqual(self.store.get_item(a["item"])["rev"], 2)
        self.assertEqual(self.store.get_item(b["item"])["rev"], 2)
        rows = self.raw_query(
            "SELECT item_id FROM event_items WHERE event_id = ?", (ev["id"],)
        )
        self.assertEqual(len(rows), 2)

    def test_batch_is_all_or_nothing(self):
        a = self.open_item()
        b = self.open_item()
        self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.verified",
            data={"reason": "first"},
            batch_items=[
                {"item": b["item"], "expected_version": self.store.item_version(b["item"])}
            ],
        )
        before = self.store.count_events()
        with self.assertRaises(StaleWrite):
            self.store.append_event(
                entity=self.entity,
                actor=self.actor,
                type="item.verified",
                data={"reason": "second"},
                batch_items=[
                    {"item": a["item"], "expected_version": self.store.item_version(a["item"])},
                    {"item": b["item"], "expected_version": "ver_guessed"},
                ],
            )
        self.assertEqual(self.store.count_events(), before)
        self.assertEqual(self.store.get_item(a["item"])["rev"], 1)

    def test_batch_rejects_foreign_or_unknown_items(self):
        self.open_item()
        other = self.store.append_event(
            entity=self.entity_b,
            actor=self.actor,
            type="item.opened",
            data={"label": "L", "owner": self.actor},
        )
        for bad in (other["item"], "itm_missing"):
            with self.subTest(item=bad):
                with self.assertRaises(UnknownItem):
                    self.store.append_event(
                        entity=self.entity,
                        actor=self.actor,
                        type="item.verified",
                        data={"reason": "x"},
                        batch_items=[{"item": bad, "expected_version": "ver_x"}],
                    )
        self.assertEqual(self.store.count_events(), 2)

    def test_items_in_data_are_refused(self):
        a = self.open_item()
        with self.assertRaises(InvalidEvent):
            self.store.append_event(
                entity=self.entity,
                actor=self.actor,
                type="item.verified",
                data={"items": [a["item"]]},
                batch_items=[
                    {"item": a["item"], "expected_version": self.store.item_version(a["item"])}
                ],
            )


class ValidationTests(StoreTestCase):
    def test_unknown_type_refused(self):
        with self.assertRaises(UnknownEventType):
            self.store.append_event(
                entity=self.entity, actor=self.actor, type="item.exploded", data={}
            )

    def test_deferred_supersede_type_refused(self):
        with self.assertRaises(UnknownEventType):
            self.store.append_event(
                entity=self.entity, actor=self.actor, type="item.superseded", data={}
            )

    def test_gated_authorised_without_a_token_is_refused(self):
        a = self.open_item()
        with self.assertRaises(ApprovalRequired):
            self.store.append_event(
                entity=self.entity,
                actor=self.actor,
                type="payment.authorised",
                item=a["item"],
                data={"action": {}},
                expected_version=self.store.item_version(a["item"]),
            )

    def test_unknown_gated_subtype_refused(self):
        with self.assertRaises(UnknownEventType):
            self.store.append_event(
                entity=self.entity,
                actor=self.actor,
                type="payment.cancelled",
                data={},
            )

    def test_owner_noop_refused(self):
        a = self.open_item()
        with self.assertRaises(InvalidEvent):
            self.store.append_event(
                entity=self.entity,
                actor=self.actor,
                type="item.owner_set",
                item=a["item"],
                data={"owner": self.actor},
                expected_version=self.store.item_version(a["item"]),
            )

    def test_illegal_transition_refused(self):
        a = self.open_item()
        with self.assertRaises(InvalidEvent):
            self.store.append_event(
                entity=self.entity,
                actor=self.actor,
                type="item.unblocked",
                item=a["item"],
                data={},
                expected_version=self.store.item_version(a["item"]),
            )

    def test_data_cannot_move_status(self):
        a = self.open_item()
        self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.blocked",
            item=a["item"],
            data={"reason": "x", "status": "closed"},
            expected_version=self.store.item_version(a["item"]),
        )
        self.assertEqual(self.store.get_item(a["item"])["status"], "blocked")

    def test_from_must_match_projection(self):
        a = self.open_item()
        with self.assertRaises(InvalidEvent):
            self.store.append_event(
                entity=self.entity,
                actor=self.actor,
                type="item.owner_set",
                item=a["item"],
                data={"owner": "prn_2", "from": "prn_wrong"},
                expected_version=self.store.item_version(a["item"]),
            )

    def test_float_in_data_refused(self):
        with self.assertRaises(LedgerError):
            self.open_item(due=1.5)

    def test_source_only_on_open(self):
        a = self.open_item()
        with self.assertRaises(InvalidEvent):
            self.store.append_event(
                entity=self.entity,
                actor=self.actor,
                type="item.closed",
                item=a["item"],
                data={},
                source="mail:1",
                expected_version=self.store.item_version(a["item"]),
            )


class HardeningTests(StoreTestCase):
    """Fixes from the M1+M2 verification report."""

    def test_F1_item_id_is_global_and_caller_supplied_is_ignored(self):
        a = self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.opened",
            data={"label": "L", "owner": self.actor},
            item="itm_shared",
        )
        b = self.store.append_event(
            entity=self.entity_b,
            actor=self.actor,
            type="item.opened",
            data={"label": "L", "owner": self.actor},
            item="itm_shared",
        )
        self.assertNotEqual(a["item"], b["item"])
        self.assertNotEqual(a["item"], "itm_shared")
        # the DB constraint backs it up: one item id cannot be inserted twice
        with self.assertRaises(sqlite3.DatabaseError):
            self.raw(
                "INSERT INTO items"
                "(item, entity, status, created_seq, last_seq, rev) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (a["item"], self.entity_b, "open", 1, 1, 1),
            )

    def test_F1_get_item_in_is_entity_scoped(self):
        a = self.open_item()
        self.assertIsNotNone(self.store.get_item_in(self.entity, a["item"]))
        self.assertIsNone(self.store.get_item_in(self.entity_b, a["item"]))

    def test_F2_idempotency_key_is_scoped_to_entity(self):
        e1 = self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.opened",
            data={"label": "A", "owner": self.actor},
            idem="shared-key",
        )
        e2 = self.store.append_event(
            entity=self.entity_b,
            actor=self.actor,
            type="item.opened",
            data={"label": "B", "owner": self.actor},
            idem="shared-key",
        )
        self.assertNotEqual(e1["id"], e2["id"])
        # the same key in the same entity is still idempotent
        e3 = self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.opened",
            data={"label": "A", "owner": self.actor},
            idem="shared-key",
        )
        self.assertEqual(e3["id"], e1["id"])

    def test_F3_caller_supplied_time_is_ignored(self):
        ev = self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.opened",
            data={"label": "L", "owner": self.actor},
            at="1999-01-01T00:00:00.000Z",
        )
        self.assertNotEqual(ev["at"], "1999-01-01T00:00:00.000Z")
        self.assertTrue(ev["at"].endswith("Z"))

    def test_F4_owner_change_on_closed_item_is_refused(self):
        a = self.open_item()
        self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.closed",
            item=a["item"],
            data={"reason": "done"},
            expected_version=self.store.item_version(a["item"]),
        )
        with self.assertRaises(InvalidEvent):
            self.store.append_event(
                entity=self.entity,
                actor=self.actor,
                type="item.owner_set",
                item=a["item"],
                data={"owner": "prn_x"},
                expected_version=self.store.item_version(a["item"]),
            )

    def test_entity_and_actor_in_data_are_not_sealed(self):
        ev = self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.opened",
            data={
                "label": "L",
                "owner": self.actor,
                "entity": "ent_evil",
                "actor": "evil",
            },
        )
        self.assertEqual(ev["entity"], self.entity)
        self.assertEqual(ev["actor"], self.actor)
        self.assertNotIn("entity", ev["data"])
        self.assertNotIn("actor", ev["data"])


class AdminListTests(StoreTestCase):
    """The local admin CLI reads entity/principal metadata (never a secret)."""

    def test_list_entities_detail_includes_the_trial_entity(self):
        rows = {e["entity"]: e for e in self.store.list_entities_detail()}
        self.assertIn(self.entity, rows)
        self.assertEqual(rows[self.entity]["name"], "Ent A")
        self.assertIn("created_at", rows[self.entity])

    def test_list_principals_includes_kind_and_name(self):
        rows = {p["principal"]: p for p in self.store.list_principals()}
        self.assertIn(self.actor, rows)
        self.assertEqual(rows[self.actor]["kind"], "agent")
        self.assertEqual(rows[self.actor]["name"], "Agent A")


if __name__ == "__main__":
    unittest.main()
