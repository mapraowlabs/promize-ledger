import unittest

from ledger.canonical import (
    HASH_ALG,
    HASH_VERSION,
    canonical_json,
    event_hash,
    hash_ok,
    sealed_payload,
)


def _event(**over):
    event = {
        "id": "evt_1",
        "seq": 1,
        "at": "2026-01-01T00:00:00.000Z",
        "v": 1,
        "entity": "ent_1",
        "item": "itm_1",
        "actor": "prn_1",
        "type": "item.opened",
        "data": {"a": 1},
        "prev": "",
        "approval": None,
    }
    event.update(over)
    event["hash"] = event_hash(event)
    return event


class CanonicalTests(unittest.TestCase):
    def test_key_order_is_irrelevant(self):
        self.assertEqual(canonical_json({"b": 1, "a": 2}), '{"a":2,"b":1}')

    def test_floats_are_refused(self):
        with self.assertRaises(ValueError):
            canonical_json({"x": 1.5})

    def test_unicode_round_trips(self):
        text = "zażółć gęślą jaźń"
        self.assertIn(text, canonical_json({"a": text}))

    def test_seal_covers_approval(self):
        a = _event()
        b = _event(approval={"token": "apv_x", "at": "2026-01-01T00:00:00.000Z"})
        self.assertNotEqual(a["hash"], b["hash"])

    def test_seal_covers_prev(self):
        a = _event(prev="")
        b = _event(prev="sha256:abc")
        self.assertNotEqual(a["hash"], b["hash"])

    def test_hash_is_deterministic_and_prefixed(self):
        a = _event()
        b = _event()
        self.assertEqual(a["hash"], b["hash"])
        self.assertTrue(a["hash"].startswith(HASH_ALG + ":"))
        self.assertTrue(hash_ok(a))

    def test_payload_pins_algorithm_and_version(self):
        payload = sealed_payload(_event())
        self.assertEqual(payload["alg"], HASH_ALG)
        self.assertEqual(payload["hv"], HASH_VERSION)

    def test_tampered_event_fails_hash(self):
        event = _event()
        event["data"] = {"a": 2}
        self.assertFalse(hash_ok(event))


if __name__ == "__main__":
    unittest.main()
