import contextlib
import io
import os
import sqlite3
import unittest

from ledger import approval
from ledger import approval_cli
from ledger.canonical import event_hash
from ledger.errors import (
    ApprovalDenied,
    ApprovalRequired,
    InvalidEvent,
    LedgerError,
    UnknownEventType,
)

from .util import StoreTestCase

KEY = b"approval-key-0123456789abcdef-32b"


class ApprovalTestCase(StoreTestCase):
    def setUp(self):
        super().setUp()
        self.store.approval_key = KEY
        self.approver = self.store.create_principal("Approver", "agent", actor="admin")

    def open_and_version(self):
        event = self.open_item()
        return event, self.store.item_version(event["item"])

    def issue(
        self,
        event_type,
        action=None,
        *,
        item,
        ttl_seconds=300,
        approver=None,
        issued_at=None,
        nonce=None,
    ):
        return approval.issue_token(
            KEY,
            entity=self.entity,
            item=item,
            type=event_type,
            approver=approver or self.approver,
            action=action or {},
            ttl_seconds=ttl_seconds,
            issued_at=issued_at,
            nonce=nonce,
        )

    def append_authorised(self, item, version, token, event_type="payment.authorised", action=None):
        return self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type=event_type,
            item=item,
            data={"action": action or {}},
            approval_token=token,
            expected_version=version,
        )


class TokenFormatTests(ApprovalTestCase):
    def test_action_digest_is_deterministic_and_covers_the_action(self):
        a = approval.action_digest("payment.authorised", "ent_a", "itm_1", {"amount": 10})
        b = approval.action_digest("payment.authorised", "ent_a", "itm_1", {"amount": 10})
        c = approval.action_digest("payment.authorised", "ent_a", "itm_1", {"amount": 11})
        d = approval.action_digest("signature.authorised", "ent_a", "itm_1", {"amount": 10})
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)
        self.assertNotEqual(a, d)
        self.assertTrue(a.startswith("sha256:"))

    def test_issue_and_verify_round_trip(self):
        issued = self.issue("payment.authorised", {"amount": 10}, item="itm_1")
        payload = approval.verify_token(
            issued["token"],
            KEY,
            entity=self.entity,
            item="itm_1",
            type="payment.authorised",
            action={"amount": 10},
            actor=self.actor,
        )
        self.assertEqual(payload["approver"], self.approver)
        self.assertEqual(payload["v"], approval.TOKEN_VERSION)
        self.assertEqual(payload["alg"], approval.TOKEN_ALG)

    def test_wrong_key_and_tampering_are_refused(self):
        issued = self.issue("payment.authorised", {}, item="itm_1")
        with self.assertRaises(ApprovalDenied):
            approval.verify_token(
                issued["token"], b"x" * 32,
                entity=self.entity, item="itm_1",
                type="payment.authorised", action={}, actor=self.actor,
            )
        token = issued["token"]
        tampered = token[:-2] + ("AA" if token[-2:] != "AA" else "BB")
        with self.assertRaises(ApprovalDenied):
            approval.verify_token(
                tampered, KEY,
                entity=self.entity, item="itm_1",
                type="payment.authorised", action={}, actor=self.actor,
            )

    def test_token_is_bound_to_entity_item_type_and_digest(self):
        issued = self.issue("payment.authorised", {"amount": 10}, item="itm_1")
        for kwargs in (
            {"entity": "ent_other", "item": "itm_1", "type": "payment.authorised", "action": {"amount": 10}},
            {"entity": self.entity, "item": "itm_2", "type": "payment.authorised", "action": {"amount": 10}},
            {"entity": self.entity, "item": "itm_1", "type": "signature.authorised", "action": {"amount": 10}},
            {"entity": self.entity, "item": "itm_1", "type": "payment.authorised", "action": {"amount": 99}},
        ):
            with self.subTest(**kwargs):
                with self.assertRaises(ApprovalDenied):
                    approval.verify_token(issued["token"], KEY, actor=self.actor, **kwargs)

    def test_expired_and_future_tokens_are_refused(self):
        expired = self.issue("payment.authorised", {}, item="itm_1", ttl_seconds=-1)
        with self.assertRaises(ApprovalDenied):
            approval.verify_token(
                expired["token"], KEY, entity=self.entity, item="itm_1",
                type="payment.authorised", action={}, actor=self.actor,
            )
        future = self.issue(
            "payment.authorised", {}, item="itm_1",
            issued_at="2999-01-01T00:00:00.000Z", ttl_seconds=10,
        )
        with self.assertRaises(ApprovalDenied):
            approval.verify_token(
                future["token"], KEY, entity=self.entity, item="itm_1",
                type="payment.authorised", action={}, actor=self.actor,
            )

    def test_key_file_must_be_private(self):
        path = self.base / "approval.key"
        approval.save_key(path, KEY)
        self.assertEqual(approval.load_key(path), KEY)
        os.chmod(path, 0o644)
        with self.assertRaises(ApprovalDenied):
            approval.load_key(path)

    def test_cli_keygen_then_issue(self):
        path = self.base / "cli.key"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(approval_cli.main(["keygen", "--key-file", str(path)]), 0)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = approval_cli.main(
                [
                    "issue", "--key-file", str(path),
                    "--entity", self.entity, "--item", "itm_1",
                    "--type", "payment.authorised",
                    "--approver", self.approver,
                    "--action", '{"amount": 1}',
                ]
            )
        self.assertEqual(code, 0)
        token = buffer.getvalue().strip().splitlines()[0]
        payload = approval.verify_token(
            token, approval.load_key(path),
            entity=self.entity, item="itm_1",
            type="payment.authorised", action={"amount": 1}, actor=self.actor,
        )
        self.assertEqual(payload["approver"], self.approver)


class GatedStoreTests(ApprovalTestCase):
    def test_authorised_without_a_token_is_refused(self):
        _event, version = self.open_and_version()
        with self.assertRaises(ApprovalRequired):
            self.store.append_event(
                entity=self.entity, actor=self.actor, type="payment.authorised",
                item=self.store.list_items(self.entity)[0]["item"],
                data={"action": {}}, expected_version=version,
            )

    def test_authorised_with_a_valid_token_is_recorded_and_consumed(self):
        event, version = self.open_and_version()
        issued = self.issue("payment.authorised", {"amount": 10}, item=event["item"])
        stored = self.append_authorised(
            event["item"], version, issued["token"],
            action={"amount": 10},
        )
        self.assertEqual(stored["type"], "payment.authorised")
        self.assertEqual(stored["approval"]["approver"], self.approver)
        self.assertEqual(
            stored["approval"]["digest"],
            approval.action_digest("payment.authorised", self.entity, event["item"], {"amount": 10}),
        )
        nonce = self.raw_query(
            "SELECT nonce FROM approval_nonces WHERE nonce = ?",
            (issued["payload"]["nonce"],),
        )
        self.assertTrue(nonce)
        self.assertTrue(self.store.verify_chain()["ok"])
        self.assertTrue(self.store.verify_projection()["ok"])

    def test_a_token_is_single_use(self):
        event, version = self.open_and_version()
        issued = self.issue("payment.authorised", {}, item=event["item"])
        self.append_authorised(event["item"], version, issued["token"])
        with self.assertRaises(ApprovalDenied):
            self.append_authorised(
                event["item"], self.store.item_version(event["item"]), issued["token"]
            )

    def test_separation_of_duties_is_enforced(self):
        event, version = self.open_and_version()
        issued = self.issue(
            "payment.authorised", {}, item=event["item"], approver=self.actor
        )
        with self.assertRaises(ApprovalDenied):
            self.append_authorised(event["item"], version, issued["token"])

    def test_unknown_approver_is_refused(self):
        event, version = self.open_and_version()
        issued = self.issue(
            "payment.authorised", {}, item=event["item"], approver="prn_ghost"
        )
        with self.assertRaises(ApprovalDenied):
            self.append_authorised(event["item"], version, issued["token"])

    def test_action_digest_mismatch_is_refused(self):
        event, version = self.open_and_version()
        issued = self.issue("payment.authorised", {"amount": 10}, item=event["item"])
        with self.assertRaises(ApprovalDenied):
            self.append_authorised(
                event["item"], version, issued["token"], action={"amount": 999}
            )

    def test_approval_key_not_configured_is_refused(self):
        self.store.approval_key = None
        event, version = self.open_and_version()
        issued = self.issue("payment.authorised", {}, item=event["item"])
        with self.assertRaises(ApprovalDenied):
            self.append_authorised(event["item"], version, issued["token"])

    def test_the_approval_block_is_inside_the_event_hash(self):
        event, version = self.open_and_version()
        issued = self.issue("payment.authorised", {}, item=event["item"])
        stored = self.append_authorised(event["item"], version, issued["token"])
        without = dict(stored)
        without["approval"] = None
        self.assertNotEqual(event_hash(without), stored["hash"])

    def test_gated_type_inside_a_batch_is_refused(self):
        event, version = self.open_and_version()
        issued = self.issue("payment.authorised", {}, item=event["item"])
        with self.assertRaises(InvalidEvent):
            self.store.append_event(
                entity=self.entity, actor=self.actor, type="payment.authorised",
                item=event["item"], data={"action": {}},
                approval_token=issued["token"], expected_version=version,
                batch_items=[{"item": event["item"], "expected_version": version}],
            )

    def test_unknown_gated_subtype_is_refused(self):
        with self.assertRaises(UnknownEventType):
            self.store.append_event(
                entity=self.entity, actor=self.actor, type="payment.cancelled",
                item="itm_x", data={}, expected_version="ver_x",
            )


class GatedOutcomeTests(ApprovalTestCase):
    def _authorised(self):
        event, version = self.open_and_version()
        issued = self.issue("payment.authorised", {}, item=event["item"])
        auth = self.append_authorised(event["item"], version, issued["token"])
        return event, auth

    def test_outcome_needs_a_real_authorised_event(self):
        event, version = self.open_and_version()
        with self.assertRaises(InvalidEvent):
            self.store.append_event(
                entity=self.entity, actor=self.actor, type="payment.executed",
                item=event["item"],
                data={"authorised_event_id": "evt_nope", "external_ref": "bank:1"},
                expected_version=version,
            )

    def test_outcome_then_double_outcome(self):
        event, auth = self._authorised()
        version = self.store.item_version(event["item"])
        outcome = self.store.append_event(
            entity=self.entity, actor=self.actor, type="payment.executed",
            item=event["item"],
            data={"authorised_event_id": auth["id"], "external_ref": "bank:1"},
            expected_version=version,
        )
        self.assertEqual(outcome["type"], "payment.executed")
        self.assertIsNone(outcome["approval"])
        with self.assertRaises(InvalidEvent):
            self.store.append_event(
                entity=self.entity, actor=self.actor, type="payment.failed",
                item=event["item"],
                data={"authorised_event_id": auth["id"], "external_ref": "bank:2"},
                expected_version=self.store.item_version(event["item"]),
            )

    def test_outcome_of_the_wrong_kind_is_refused(self):
        event, auth = self._authorised()
        with self.assertRaises(InvalidEvent):
            self.store.append_event(
                entity=self.entity, actor=self.actor, type="signature.executed",
                item=event["item"],
                data={"authorised_event_id": auth["id"], "external_ref": "doc:1"},
                expected_version=self.store.item_version(event["item"]),
            )

    def test_outcome_with_a_token_is_refused(self):
        event, auth = self._authorised()
        issued = self.issue("payment.authorised", {}, item=event["item"])
        with self.assertRaises(InvalidEvent):
            self.store.append_event(
                entity=self.entity, actor=self.actor, type="payment.executed",
                item=event["item"],
                data={"authorised_event_id": auth["id"], "external_ref": "bank:1"},
                approval_token=issued["token"],
                expected_version=self.store.item_version(event["item"]),
            )


class NonCanonicalValueTests(ApprovalTestCase):
    """F11: a float/NaN/Infinity in caller JSON is a typed refusal, never an
    untyped ValueError, and it consumes no nonce."""

    def _nonce_count(self):
        return self.raw_query("SELECT COUNT(*) FROM approval_nonces")[0][0]

    def test_float_nan_and_infinity_in_action_are_typed_refusals(self):
        event, version = self.open_and_version()
        issued = self.issue("payment.authorised", {"amount": 1}, item=event["item"])
        for bad in (1.5, float("nan"), float("inf"), float("-inf")):
            with self.subTest(bad=bad):
                with self.assertRaises(LedgerError) as caught:
                    self.append_authorised(
                        event["item"], version, issued["token"],
                        action={"amount": bad},
                    )
                self.assertIsInstance(caught.exception, InvalidEvent)
                # Still a ValueError, so M1 callers are not broken.
                self.assertIsInstance(caught.exception, ValueError)
                self.assertEqual(self._nonce_count(), 0)
                self.assertEqual(self.store.count_events(), 1)

    def test_float_in_data_is_a_typed_refusal(self):
        event, version = self.open_and_version()
        with self.assertRaises(LedgerError) as caught:
            self.store.append_event(
                entity=self.entity, actor=self.actor, type="item.blocked",
                item=event["item"], data={"reason": "x", "amount": 1.5},
                expected_version=version,
            )
        self.assertIsInstance(caught.exception, InvalidEvent)
        self.assertEqual(self.store.count_events(), 1)


class GatedClosedItemTests(ApprovalTestCase):
    """F11b: a closed or terminal item cannot be authorised, and the refusal
    happens before the token's nonce is consumed."""

    def _nonce_count(self):
        return self.raw_query("SELECT COUNT(*) FROM approval_nonces")[0][0]

    def test_authorised_on_a_closed_item_is_refused_before_the_nonce(self):
        a, a_version = self.open_and_version()
        b, b_version = self.open_and_version()
        shared = "shared-nonce-closed-item"
        token_a = self.issue(
            "payment.authorised", {"amount": 1}, item=a["item"], nonce=shared
        )
        token_b = self.issue(
            "payment.authorised", {"amount": 1}, item=b["item"], nonce=shared
        )
        self.store.append_event(
            entity=self.entity, actor=self.actor, type="item.closed",
            item=a["item"], data={"reason": "done"}, expected_version=a_version,
        )
        with self.assertRaises(InvalidEvent):
            self.append_authorised(
                a["item"], self.store.item_version(a["item"]), token_a["token"],
                action={"amount": 1},
            )
        self.assertEqual(self._nonce_count(), 0, "the refused authorise consumed a nonce")
        # The same nonce still works on an open item: nothing was consumed.
        stored = self.append_authorised(
            b["item"], b_version, token_b["token"], action={"amount": 1}
        )
        self.assertEqual(stored["type"], "payment.authorised")
        self.assertEqual(self._nonce_count(), 1)

    def test_each_gated_kind_is_refused_on_a_closed_item(self):
        for kind in ("payment", "signature", "message"):
            with self.subTest(kind=kind):
                event, version = self.open_and_version()
                event_type = f"{kind}.authorised"
                issued = self.issue(event_type, {}, item=event["item"])
                self.store.append_event(
                    entity=self.entity, actor=self.actor, type="item.closed",
                    item=event["item"], data={"reason": "x"},
                    expected_version=version,
                )
                with self.assertRaises(InvalidEvent):
                    self.store.append_event(
                        entity=self.entity, actor=self.actor, type=event_type,
                        item=event["item"], data={"action": {}},
                        approval_token=issued["token"],
                        expected_version=self.store.item_version(event["item"]),
                    )

    def test_authorised_on_a_dropped_terminal_item_is_refused(self):
        event, version = self.open_and_version()
        issued = self.issue("payment.authorised", {}, item=event["item"])
        self.store.append_event(
            entity=self.entity, actor=self.actor, type="item.dropped",
            item=event["item"], data={"reason": "x"}, expected_version=version,
        )
        with self.assertRaises(InvalidEvent):
            self.store.append_event(
                entity=self.entity, actor=self.actor,
                type="payment.authorised", item=event["item"],
                data={"action": {}}, approval_token=issued["token"],
                expected_version=self.store.item_version(event["item"]),
            )


if __name__ == "__main__":
    unittest.main()
