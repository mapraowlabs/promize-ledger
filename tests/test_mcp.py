import json
import threading
import urllib.error
import urllib.request
import unittest

from ledger import approval
from ledger.access import AccessLayer
from ledger.server import PROTOCOL_VERSION, McpServer, TOOL_DEFS

from .util import StoreTestCase

EXPECTED_TOOLS = {
    "open",
    "transition",
    "close",
    "list_open",
    "get",
    "batch_verify",
    "verify_chain",
    "whoami",
    "stats",
    # Phase-2 read-only viewer tools.
    "list_items",
    "list_entities",
    "backup_status",
    "approvals",
    "trial_report",
    # M9 admin: the one admin verb (rename only).
    "rename_entity",
}


class McpTestCase(StoreTestCase):
    def setUp(self):
        super().setUp()
        self.access = AccessLayer(self.store)
        self.access.grant_role(self.actor, self.entity, "writer", actor="admin")
        self.writer_key, self.writer_secret = self.access.mint_key(
            self.actor, self.entity, "writer", actor="admin"
        )
        self.reader = self.access.create_principal("Reader", "agent", actor="admin")
        self.access.grant_role(self.reader, self.entity, "reader", actor="admin")
        self.reader_key, self.reader_secret = self.access.mint_key(
            self.reader, self.entity, "reader", actor="admin"
        )
        self.coord = self.access.create_principal("Coord", "agent", actor="admin")
        self.coord_key, self.coord_secret = self.access.mint_key(
            self.coord, None, "coordinator", actor="admin"
        )
        self.actor_b = self.access.create_principal("Agent B", "agent", actor="admin")
        self.access.grant_role(self.actor_b, self.entity_b, "writer", actor="admin")
        self.b_key, self.b_secret = self.access.mint_key(
            self.actor_b, self.entity_b, "writer", actor="admin"
        )

        self.server = McpServer(self.access, host="127.0.0.1", port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        super().tearDown()

    # -- helpers ----------------------------------------------------------

    def rpc(self, method, params=None, *, secret=None, request_id=1):
        message = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        return self._post(json.dumps(message).encode(), secret=secret)

    def _post(self, body, *, secret=None, content_type="application/json"):
        headers = {"Content-Type": content_type}
        if secret:
            headers["Authorization"] = f"Bearer {secret}"
        request = urllib.request.Request(
            self.server.url, data=body, headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode())

    def call(self, name, args=None, *, secret):
        status, payload = self.rpc(
            "tools/call", {"name": name, "arguments": args or {}}, secret=secret
        )
        self.assertEqual(status, 200, payload)
        self.assertNotIn("error", payload, payload)
        return payload["result"]

    def tool(self, name, args=None, *, secret):
        result = self.call(name, args, secret=secret)
        if result.get("isError"):
            return result
        return result["structuredContent"]

    def ok(self, name, args=None, *, secret):
        result = self.call(name, args, secret=secret)
        self.assertFalse(result.get("isError"), result)
        return result["structuredContent"]


class ProtocolTests(McpTestCase):
    def test_initialize(self):
        status, payload = self.rpc(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        )
        self.assertEqual(status, 200)
        result = payload["result"]
        self.assertEqual(result["protocolVersion"], PROTOCOL_VERSION)
        self.assertEqual(result["serverInfo"]["name"], "promize-ai-ledger")
        self.assertIn("tools", result["capabilities"])

    def test_tools_list_is_exactly_the_plan(self):
        status, payload = self.rpc("tools/list", {})
        self.assertEqual(status, 200)
        names = {tool["name"] for tool in payload["result"]["tools"]}
        self.assertEqual(names, EXPECTED_TOOLS)
        self.assertEqual(len(TOOL_DEFS), len(EXPECTED_TOOLS))
        for tool in payload["result"]["tools"]:
            self.assertIn("inputSchema", tool)

    def test_transition_help_names_the_real_types(self):
        # The help used to list bare owner_set/blocked/... while the accepted
        # types are the item.* names; the description must name the real ones.
        desc = next(t for t in TOOL_DEFS if t["name"] == "transition")["description"]
        for kind in (
            "item.owner_set",
            "item.blocked",
            "item.unblocked",
            "item.dropped",
        ):
            self.assertIn(kind, desc)

    def test_unknown_method_is_a_jsonrpc_error(self):
        status, payload = self.rpc("does/not/exist", {}, secret=self.writer_secret)
        self.assertEqual(status, 200)
        self.assertEqual(payload["error"]["code"], -32601)

    def test_unknown_tool_is_a_jsonrpc_error(self):
        status, payload = self.rpc(
            "tools/call", {"name": "nope", "arguments": {}}, secret=self.writer_secret
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["error"]["code"], -32602)

    def test_malformed_json_is_a_parse_error(self):
        status, payload = self._post(b"{not json")
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"]["code"], -32700)

    def test_get_returns_405(self):
        request = urllib.request.Request(self.server.url, method="GET")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(caught.exception.code, 405)


class AuthDoorTests(McpTestCase):
    def test_whoami_resolves_from_the_key(self):
        who = self.ok("whoami", secret=self.writer_secret)
        self.assertEqual(who["principal"], self.actor)
        self.assertEqual(who["entity"], self.entity)
        self.assertEqual(who["role"], "writer")

    def test_missing_key_is_a_tool_error_and_is_logged(self):
        result = self.call("whoami", secret=None)
        self.assertTrue(result["isError"])
        self.assertIn("missing key", result["content"][0]["text"])
        row = self.raw_query(
            "SELECT outcome, reason FROM call_log WHERE tool = 'whoami' "
            "ORDER BY rowid DESC LIMIT 1"
        )[0]
        self.assertEqual(row[0], "refused")
        self.assertIn("missing key", row[1])

    def test_bad_key_is_a_tool_error_and_is_logged(self):
        result = self.call("whoami", secret="pzk.key_nope.bad")
        self.assertTrue(result["isError"])
        self.assertIn("AuthError", result["content"][0]["text"])
        row = self.raw_query(
            "SELECT outcome, reason FROM call_log WHERE tool = 'authenticate' "
            "ORDER BY rowid DESC LIMIT 1"
        )[0]
        self.assertEqual(row[0], "refused")

    def test_reader_write_is_refused_and_logged(self):
        result = self.call("open", {"label": "L", "owner": self.actor}, secret=self.reader_secret)
        self.assertTrue(result["isError"])
        self.assertIn("AccessDenied", result["content"][0]["text"])
        self.assertEqual(self.store.count_events(), 0)
        row = self.raw_query(
            "SELECT outcome, reason FROM call_log WHERE tool = 'open' "
            "ORDER BY rowid DESC LIMIT 1"
        )[0]
        self.assertEqual(row[0], "refused")


class ToolTests(McpTestCase):
    def test_open_list_get_round_trip(self):
        ev = self.ok(
            "open",
            {"label": "Invoice", "title": "Contractor invoice", "owner": self.actor},
            secret=self.writer_secret,
        )
        self.assertTrue(ev["item"].startswith("itm_"))
        self.assertEqual(ev["type"], "item.opened")
        self.assertTrue(ev["version_token"].startswith("ver_"))

        page = self.ok("list_open", {}, secret=self.writer_secret)
        self.assertEqual(len(page["items"]), 1)
        self.assertIsNone(page["next_cursor"])

        got = self.ok("get", {"item": ev["item"]}, secret=self.writer_secret)
        self.assertEqual(got["item"]["title"], "Contractor invoice")
        self.assertEqual(len(got["events"]), 1)

    def test_transition_close_and_batch_verify(self):
        a = self.ok("open", {"label": "A", "owner": self.actor}, secret=self.writer_secret)
        b = self.ok("open", {"label": "B", "owner": self.actor}, secret=self.writer_secret)

        blocked = self.ok(
            "transition",
            {
                "item": a["item"],
                "type": "item.blocked",
                "reason": "waiting",
                "expected_version": a["version_token"],
            },
            secret=self.writer_secret,
        )
        self.assertEqual(blocked["status"], "blocked")

        closed = self.ok(
            "close",
            {
                "item": a["item"],
                "expected_version": blocked["version_token"],
                "reason": "done",
            },
            secret=self.writer_secret,
        )
        self.assertEqual(closed["status"], "closed")

        batch = self.ok(
            "batch_verify",
            {
                "items": [
                    {"item": b["item"], "expected_version": b["version_token"]}
                ],
                "reason": "briefing",
            },
            secret=self.writer_secret,
        )
        self.assertEqual(batch["count"], 1)

    def test_entity_and_actor_arguments_are_inert(self):
        ev = self.ok(
            "open",
            {"label": "L", "owner": self.actor, "entity": "ent_evil", "actor": "evil"},
            secret=self.writer_secret,
        )
        # the writer can see it in its own entity
        self.assertIsNotNone(
            self.ok("get", {"item": ev["item"]}, secret=self.writer_secret)["item"]
        )
        # the other entity's key gets nothing
        self.assertIsNone(
            self.ok("get", {"item": ev["item"]}, secret=self.b_secret)["item"]
        )
        events = self.store.list_events(self.entity)
        self.assertEqual(events[0]["entity"], self.entity)
        self.assertEqual(events[0]["actor"], self.actor)

    def test_wrong_entity_read_returns_nothing(self):
        ev = self.ok("open", {"label": "L", "owner": self.actor}, secret=self.writer_secret)
        self.assertIsNone(self.ok("get", {"item": ev["item"]}, secret=self.b_secret)["item"])
        self.assertEqual(self.ok("list_open", {}, secret=self.b_secret)["items"], [])

    def test_coordinator_list_is_nonsensitive(self):
        self.ok(
            "open",
            {"label": "A-label", "title": "SECRET-A", "owner": self.actor},
            secret=self.writer_secret,
        )
        page = self.ok("list_open", {}, secret=self.coord_secret)
        self.assertEqual(len(page["items"]), 1)
        self.assertEqual(
            set(page["items"][0]), {"item", "label", "owner", "status", "due"}
        )
        self.assertNotIn("SECRET", json.dumps(page))

    def test_verify_chain_is_scoped(self):
        self.ok("open", {"label": "L", "owner": self.actor}, secret=self.writer_secret)
        report = self.ok("verify_chain", {}, secret=self.writer_secret)
        self.assertTrue(report["ok"])
        self.assertEqual(report["checked"], 1)

    def test_bad_cursor_is_a_tool_error(self):
        ev = self.ok("open", {"label": "L", "owner": self.actor}, secret=self.writer_secret)
        result = self.call(
            "get", {"item": ev["item"], "cursor": "!!not-base64!!"}, secret=self.writer_secret
        )
        self.assertTrue(result["isError"])
        self.assertIn("InvalidEvent", result["content"][0]["text"])


class PagingTests(McpTestCase):
    def test_list_open_pages_by_cursor(self):
        for index in range(3):
            self.ok(
                "open", {"label": f"L{index}", "owner": self.actor}, secret=self.writer_secret
            )
        first = self.ok("list_open", {"limit": 2}, secret=self.writer_secret)
        self.assertEqual(len(first["items"]), 2)
        self.assertIsNotNone(first["next_cursor"])

        second = self.ok(
            "list_open",
            {"limit": 2, "cursor": first["next_cursor"]},
            secret=self.writer_secret,
        )
        self.assertEqual(len(second["items"]), 1)
        self.assertIsNone(second["next_cursor"])

    def test_get_pages_history_by_cursor(self):
        ev = self.ok("open", {"label": "L", "owner": self.actor}, secret=self.writer_secret)
        self.ok(
            "transition",
            {
                "item": ev["item"],
                "type": "item.blocked",
                "reason": "waiting",
                "expected_version": ev["version_token"],
            },
            secret=self.writer_secret,
        )
        first = self.ok("get", {"item": ev["item"], "limit": 1}, secret=self.writer_secret)
        self.assertEqual(len(first["events"]), 1)
        self.assertIsNotNone(first["next_cursor"])

        second = self.ok(
            "get",
            {"item": ev["item"], "limit": 1, "cursor": first["next_cursor"]},
            secret=self.writer_secret,
        )
        self.assertEqual(len(second["events"]), 1)
        self.assertIsNone(second["next_cursor"])


class CallLogDoorTests(McpTestCase):
    def test_every_read_is_logged_with_correlation(self):
        self.ok(
            "list_open",
            {"purpose": "briefing", "routine_run": "run-9"},
            secret=self.writer_secret,
        )
        row = self.raw_query(
            "SELECT caller, principal, entity, routine_run, purpose, result_count, "
            "outcome FROM call_log WHERE tool = 'list_open' ORDER BY rowid DESC LIMIT 1"
        )[0]
        self.assertEqual(row[0], self.writer_key)
        self.assertEqual(row[1], self.actor)
        self.assertEqual(row[2], self.entity)
        self.assertEqual(row[3], "run-9")
        self.assertEqual(row[4], "briefing")
        self.assertEqual(row[5], 0)
        self.assertEqual(row[6], "ok")

    def test_refused_stale_write_logged_and_nothing_written(self):
        ev = self.ok("open", {"label": "L", "owner": self.actor}, secret=self.writer_secret)
        before = self.store.count_events()
        result = self.call(
            "close",
            {"item": ev["item"], "expected_version": "ver_guessed"},
            secret=self.writer_secret,
        )
        self.assertTrue(result["isError"])
        self.assertIn("StaleWrite", result["content"][0]["text"])
        self.assertEqual(self.store.count_events(), before)
        row = self.raw_query(
            "SELECT outcome, reason FROM call_log WHERE tool = 'close' "
            "ORDER BY rowid DESC LIMIT 1"
        )[0]
        self.assertEqual(row[0], "refused")
        self.assertIn("StaleWrite", row[1])


class ApprovalDoorTests(McpTestCase):
    """M4 gated actions go through the existing `transition` tool."""

    def setUp(self):
        super().setUp()
        self.approval_key = b"door-approval-key-0123456789abcd"
        self.store.approval_key = self.approval_key
        self.approver = self.store.create_principal("Approver", "agent", actor="admin")

    def _token(self, item, action=None):
        return approval.issue_token(
            self.approval_key,
            entity=self.entity,
            item=item,
            type="payment.authorised",
            approver=self.approver,
            action=action or {},
        )["token"]

    def test_gated_action_through_the_door(self):
        ev = self.ok("open", {"label": "L", "owner": self.actor}, secret=self.writer_secret)
        auth = self.ok(
            "transition",
            {
                "item": ev["item"],
                "type": "payment.authorised",
                "expected_version": ev["version_token"],
                "approval_token": self._token(ev["item"], {"amount": 10}),
                "action": {"amount": 10},
            },
            secret=self.writer_secret,
        )
        self.assertEqual(auth["type"], "payment.authorised")

        outcome = self.ok(
            "transition",
            {
                "item": ev["item"],
                "type": "payment.executed",
                "expected_version": self.store.item_version(ev["item"]),
                "authorised_event_id": auth["event_id"],
                "external_ref": "bank:1",
            },
            secret=self.writer_secret,
        )
        self.assertEqual(outcome["type"], "payment.executed")

    def test_replayed_token_through_the_door_is_refused(self):
        ev = self.ok("open", {"label": "L", "owner": self.actor}, secret=self.writer_secret)
        token = self._token(ev["item"], {})
        self.ok(
            "transition",
            {
                "item": ev["item"],
                "type": "payment.authorised",
                "expected_version": ev["version_token"],
                "approval_token": token,
                "action": {},
            },
            secret=self.writer_secret,
        )
        result = self.call(
            "transition",
            {
                "item": ev["item"],
                "type": "payment.authorised",
                "expected_version": self.store.item_version(ev["item"]),
                "approval_token": token,
                "action": {},
            },
            secret=self.writer_secret,
        )
        self.assertTrue(result["isError"])
        self.assertIn("ApprovalDenied", result["content"][0]["text"])


class M3HardeningTests(McpTestCase):
    """Fixes from the M3 verification report (F8, F9, F10)."""

    def test_F8_door_validation_refusals_are_logged(self):
        # a required argument missing before the access layer is reached
        result = self.call("close", {"expected_version": "ver_x"}, secret=self.writer_secret)
        self.assertTrue(result["isError"])
        row = self.raw_query(
            "SELECT outcome, reason FROM call_log WHERE tool = 'close' "
            "ORDER BY rowid DESC LIMIT 1"
        )[0]
        self.assertEqual(row[0], "refused")
        self.assertIn("item", row[1])

        # a bad cursor decoded inside the access layer
        ev = self.ok("open", {"label": "L", "owner": self.actor}, secret=self.writer_secret)
        result = self.call(
            "get", {"item": ev["item"], "cursor": "not-a-cursor"}, secret=self.writer_secret
        )
        self.assertTrue(result["isError"])
        row = self.raw_query(
            "SELECT outcome, reason FROM call_log WHERE tool = 'get' "
            "ORDER BY rowid DESC LIMIT 1"
        )[0]
        self.assertEqual(row[0], "refused")
        self.assertIn("InvalidEvent", row[1])

    def test_F9_forged_cursor_is_refused(self):
        import base64

        body = base64.urlsafe_b64encode(
            json.dumps({"p": {"item": "itm_x"}, "q": "list_open:*:writer"}).encode()
        ).decode().rstrip("=")
        result = self.call("list_open", {"cursor": body}, secret=self.writer_secret)
        self.assertTrue(result["isError"])
        self.assertIn("cursor", result["content"][0]["text"])

    def test_F9_cursor_is_bound_to_its_query(self):
        for index in range(3):
            self.ok(
                "open", {"label": f"L{index}", "owner": self.actor}, secret=self.writer_secret
            )
        first = self.ok("list_open", {"limit": 2}, secret=self.writer_secret)
        cursor = first["next_cursor"]
        self.assertIsNotNone(cursor)
        item = first["items"][0]["item"]
        result = self.call(
            "get", {"item": item, "cursor": cursor}, secret=self.writer_secret
        )
        self.assertTrue(result["isError"])
        self.assertIn("cursor", result["content"][0]["text"])

    def test_F10_unknown_arguments_are_rejected(self):
        result = self.call("whoami", {"bogus": "x"}, secret=self.writer_secret)
        self.assertTrue(result["isError"])
        self.assertIn("unknown argument", result["content"][0]["text"])
        row = self.raw_query(
            "SELECT outcome, reason FROM call_log WHERE tool = 'whoami' "
            "ORDER BY rowid DESC LIMIT 1"
        )[0]
        self.assertEqual(row[0], "refused")

    def test_non_object_data_is_a_typed_error_without_traceback(self):
        ev = self.ok("open", {"label": "L", "owner": self.actor}, secret=self.writer_secret)
        with self.assertNoLogs(level="ERROR"):
            result = self.call(
                "transition",
                {
                    "item": ev["item"],
                    "type": "item.owner_set",
                    "expected_version": ev["version_token"],
                    "data": "not-an-object",
                },
                secret=self.writer_secret,
            )
        self.assertTrue(result["isError"])
        self.assertIn("InvalidEvent", result["content"][0]["text"])
        self.assertIn("data must be an object", result["content"][0]["text"])


class M4HardeningTests(McpTestCase):
    """F11 from the M4 review: non-canonical caller JSON is a typed refusal on
    the wire, never an "internal error", and a closed item cannot be authorised."""

    KEY = b"door-approval-key-0123456789abc"

    def _activate_approval(self):
        self.store.approval_key = self.KEY
        return self.store.create_principal("Door Approver", "agent", actor="admin")

    def test_F11_float_in_data_is_a_typed_tool_error(self):
        ev = self.ok("open", {"label": "L", "owner": self.actor}, secret=self.writer_secret)
        with self.assertNoLogs(level="ERROR"):
            result = self.call(
                "transition",
                {
                    "item": ev["item"],
                    "type": "item.blocked",
                    "expected_version": ev["version_token"],
                    "data": {"reason": "x", "amount": 1.5},
                },
                secret=self.writer_secret,
            )
        self.assertTrue(result["isError"])
        text = result["content"][0]["text"]
        self.assertNotIn("internal error", text)
        self.assertIn("NonCanonicalValue", text)
        row = self.raw_query(
            "SELECT outcome, reason FROM call_log WHERE tool = 'transition' "
            "ORDER BY rowid DESC LIMIT 1"
        )[0]
        self.assertEqual(row[0], "refused")
        self.assertIn("NonCanonicalValue", row[1])

    def test_F11_float_in_action_is_a_typed_tool_error(self):
        approver = self._activate_approval()
        ev = self.ok("open", {"label": "L", "owner": self.actor}, secret=self.writer_secret)
        issued = approval.issue_token(
            self.KEY,
            entity=self.entity,
            item=ev["item"],
            type="payment.authorised",
            approver=approver,
            action={"amount": 1},
        )
        with self.assertNoLogs(level="ERROR"):
            result = self.call(
                "transition",
                {
                    "item": ev["item"],
                    "type": "payment.authorised",
                    "expected_version": ev["version_token"],
                    "approval_token": issued["token"],
                    "action": {"amount": float("inf")},
                },
                secret=self.writer_secret,
            )
        self.assertTrue(result["isError"])
        text = result["content"][0]["text"]
        self.assertNotIn("internal error", text)
        self.assertIn("NonCanonicalValue", text)
        self.assertEqual(
            self.raw_query("SELECT COUNT(*) FROM approval_nonces")[0][0], 0
        )

    def test_F11b_authorised_on_a_closed_item_is_refused(self):
        approver = self._activate_approval()
        ev = self.ok("open", {"label": "L", "owner": self.actor}, secret=self.writer_secret)
        issued = approval.issue_token(
            self.KEY,
            entity=self.entity,
            item=ev["item"],
            type="payment.authorised",
            approver=approver,
            action={},
        )
        self.ok(
            "close",
            {"item": ev["item"], "expected_version": ev["version_token"]},
            secret=self.writer_secret,
        )
        result = self.call(
            "transition",
            {
                "item": ev["item"],
                "type": "payment.authorised",
                "expected_version": self.store.item_version(ev["item"]),
                "approval_token": issued["token"],
                "action": {},
            },
            secret=self.writer_secret,
        )
        self.assertTrue(result["isError"])
        self.assertIn("closed", result["content"][0]["text"])
        self.assertEqual(
            self.raw_query("SELECT COUNT(*) FROM approval_nonces")[0][0], 0
        )


if __name__ == "__main__":
    unittest.main()
