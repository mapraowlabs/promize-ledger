"""M6 `stats`: coordinator-only aggregate counts over the call log.

Read-only against the item store. Every scenario uses a scratch database and
either the access layer directly or the transport-independent ``McpApplication``.
"""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone

from ledger.access import AccessLayer
from ledger.errors import AccessDenied, InvalidEvent
from ledger.ids import new_id, utcnow_iso
from ledger.server import McpApplication
from ledger.stats import KNOWN_TOOLS, MAX_BUCKETS, OTHER_TOOL, READ_TOOLS, WRITE_TOOLS

from .util import StoreTestCase

FIXED_NOW = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)


class StatsTestCase(StoreTestCase):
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
        self.writer_ctx = self.access.authenticate(self.writer_secret)
        self.reader_ctx = self.access.authenticate(self.reader_secret)
        self.coord_ctx = self.access.authenticate(self.coord_secret)

    # -- helpers ----------------------------------------------------------

    def add_call(self, tool, *, outcome="ok", at=None, result_count=1, extra=None):
        columns = ["call_id", "at", "tool", "outcome", "result_count"]
        values = [new_id("cal"), at or utcnow_iso(), tool, outcome, result_count]
        for key, value in (extra or {}).items():
            columns.append(key)
            values.append(value)
        placeholders = ", ".join("?" for _ in columns)
        conn = self.store._connect()
        try:
            conn.execute(
                f"INSERT INTO call_log({', '.join(columns)}) VALUES ({placeholders})",
                tuple(values),
            )
            conn.commit()
        finally:
            conn.close()

    def stats_rows(self):
        return self.raw_query(
            "SELECT tool, outcome FROM call_log WHERE tool = 'stats' ORDER BY at"
        )


class CoordinatorOnlyTests(StatsTestCase):
    def test_writer_and_reader_are_refused_with_a_typed_error(self):
        for ctx in (self.writer_ctx, self.reader_ctx):
            with self.assertRaises(AccessDenied) as caught:
                self.access.stats(ctx)
            self.assertIn("may not read stats", str(caught.exception))
        rows = self.stats_rows()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(outcome == "refused" for _, outcome in rows))

    def test_failure_path_is_a_refusal_not_an_empty_result(self):
        result = self.access.stats(self.coord_ctx, since="2020-01-01T00:00:00Z")
        self.assertIn("buckets", result)  # the coordinator gets real aggregates
        with self.assertRaises(AccessDenied):
            self.access.stats(self.writer_ctx)
        # the writer never got a dict back; the door answers isError, tested below

    def test_door_refuses_a_writer_key_and_logs_it(self):
        app = McpApplication(self.access)
        response = app.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "stats", "arguments": {}},
            },
            {"Authorization": f"Bearer {self.writer_secret}"},
        )
        result = response["result"]
        self.assertTrue(result["isError"])
        self.assertIn("AccessDenied", result["content"][0]["text"])
        self.assertNotIn("structuredContent", result)
        self.assertEqual(self.stats_rows()[-1], ("stats", "refused"))

    def test_door_serves_the_coordinator(self):
        app = McpApplication(self.access)
        response = app.handle(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "stats", "arguments": {"bucket": "day"}},
            },
            {"Authorization": f"Bearer {self.coord_secret}"},
        )
        result = response["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"]["bucket"], "day")

    def test_tool_is_registered_and_closed(self):
        from ledger.server import TOOL_DEFS

        tool = next(t for t in TOOL_DEFS if t["name"] == "stats")
        self.assertIs(tool["inputSchema"]["additionalProperties"], False)
        self.assertEqual(
            set(tool["inputSchema"]["properties"]),
            {"since", "bucket", "purpose", "routine_run"},
        )
        self.assertEqual(tool["inputSchema"]["properties"]["bucket"]["enum"], ["hour", "day"])


class AggregateTests(StatsTestCase):
    def test_known_pattern_of_calls(self):
        self.add_call("open", at="2026-12-22T10:05:00.000Z")
        self.add_call("transition", at="2026-12-22T10:30:00.000Z")
        self.add_call("list_open", at="2026-12-22T11:01:00.000Z")
        self.add_call("get", at="2026-12-22T11:02:00.000Z")
        self.add_call("open", outcome="refused", at="2026-12-22T11:03:00.000Z")
        self.add_call("stats", at="2026-12-22T12:00:01.000Z")
        # an old call, outside the window
        self.add_call("open", at="2026-12-20T09:00:00.000Z")

        result = self.store.call_log_stats(
            since="2026-12-22T10:00:00.000Z", bucket="hour", now=FIXED_NOW
        )
        self.assertEqual(
            result["buckets"],
            [
                {"at": "2026-12-22T10:00:00Z", "reads": 0, "writes": 2, "refused": 0},
                {"at": "2026-12-22T11:00:00Z", "reads": 2, "writes": 0, "refused": 1},
                {"at": "2026-12-22T12:00:00Z", "reads": 1, "writes": 0, "refused": 0},
            ],
        )
        self.assertEqual(result["totals"]["calls"], 6)
        self.assertEqual(result["totals"]["reads"], 3)
        self.assertEqual(result["totals"]["writes"], 2)
        self.assertEqual(result["totals"]["refused"], 1)
        self.assertEqual(
            result["totals"]["by_tool"],
            {"open": 2, "transition": 1, "list_open": 1, "get": 1, "stats": 1},
        )

    def test_day_bucket_collapses_the_same_pattern(self):
        self.add_call("open", at="2026-12-22T00:05:00.000Z")
        self.add_call("close", at="2026-12-22T23:59:00.000Z")
        result = self.store.call_log_stats(
            since="2026-12-22T00:00:00.000Z", bucket="day", now=FIXED_NOW
        )
        self.assertEqual(len(result["buckets"]), 1)
        self.assertEqual(result["buckets"][0]["at"], "2026-12-22T00:00:00Z")
        self.assertEqual(result["buckets"][0]["writes"], 2)

    def test_phase2_read_tools_count_as_reads(self):
        # Alpha Writer's reads-card feedback: the phase-2 reads are reads, not `other`.
        self.add_call("list_items", at="2026-12-22T11:00:00.000Z")
        self.add_call("list_entities", at="2026-12-22T11:01:00.000Z")
        self.add_call("approvals", at="2026-12-22T11:02:00.000Z")
        result = self.store.call_log_stats(
            since="2026-12-22T10:00:00.000Z", bucket="hour", now=FIXED_NOW
        )
        self.assertEqual(result["totals"]["reads"], 3)
        self.assertEqual(result["totals"]["writes"], 0)
        self.assertNotIn(OTHER_TOOL, result["totals"]["by_tool"])
        for tool in ("list_items", "list_entities", "approvals"):
            self.assertEqual(result["totals"]["by_tool"].get(tool), 1)

    def test_classification_sets_match_the_run(self):
        # A refused write is refused, not a write; the classification never
        # counts one call in two columns.
        self.add_call("open", outcome="refused", at="2026-12-22T11:00:00.000Z")
        result = self.store.call_log_stats(
            since="2026-12-22T10:00:00.000Z", bucket="hour", now=FIXED_NOW
        )
        self.assertEqual(result["totals"], {
            "calls": 1, "reads": 0, "writes": 0, "refused": 1,
            "by_tool": {"open": 1},
        })
        self.assertTrue(READ_TOOLS.isdisjoint(WRITE_TOOLS))
        self.assertIn("stats", READ_TOOLS)
        self.assertIn("batch_verify", WRITE_TOOLS)

    def test_real_calls_are_counted(self):
        self.access.open_item(self.writer_ctx, {"label": "L", "owner": self.actor})
        with self.assertRaises(AccessDenied):
            self.access.open_item(self.reader_ctx, {"label": "L", "owner": self.actor})
        self.access.list_open(self.reader_ctx)
        result = self.access.stats(self.coord_ctx, since="2020-01-01T00:00:00Z")
        self.assertEqual(result["totals"]["writes"], 1)
        self.assertEqual(result["totals"]["reads"], 1)  # the list_open, not stats itself
        self.assertEqual(result["totals"]["refused"], 1)
        self.assertNotIn("stats", result["totals"]["by_tool"])  # current call excluded

    def test_by_tool_never_echoes_an_arbitrary_tool_name(self):
        self.add_call("open", at="2026-12-22T11:00:00.000Z")
        self.add_call("authenticate", outcome="refused", at="2026-12-22T11:01:00.000Z")
        self.add_call("a_string_a_future_caller_got_logged", at="2026-12-22T11:02:00.000Z")
        result = self.store.call_log_stats(
            since="2026-12-22T10:00:00.000Z", bucket="hour", now=FIXED_NOW
        )
        by_tool = result["totals"]["by_tool"]
        self.assertEqual(by_tool["open"], 1)
        self.assertEqual(by_tool["authenticate"], 1)
        self.assertEqual(by_tool[OTHER_TOOL], 1)
        self.assertNotIn("a_string_a_future_caller_got_logged", by_tool)
        self.assertTrue(set(by_tool) <= (KNOWN_TOOLS | {OTHER_TOOL}))
        self.assertEqual(sum(by_tool.values()), result["totals"]["calls"])

    def test_a_later_stats_call_counts_the_earlier_one(self):
        first = self.access.stats(self.coord_ctx, since="2020-01-01T00:00:00Z")
        second = self.access.stats(self.coord_ctx, since="2020-01-01T00:00:00Z")
        self.assertEqual(second["totals"]["reads"], first["totals"]["reads"] + 1)
        self.assertEqual(
            second["totals"]["by_tool"].get("stats", 0),
            first["totals"]["by_tool"].get("stats", 0) + 1,
        )


class WindowTests(StatsTestCase):
    def test_empty_window_is_all_zeroes(self):
        result = self.store.call_log_stats(
            since="2025-01-01T00:00:00.000Z", bucket="hour", now=FIXED_NOW
        )
        self.assertEqual(result["buckets"], [])
        self.assertEqual(
            result["totals"],
            {"calls": 0, "reads": 0, "writes": 0, "refused": 0, "by_tool": {}},
        )

    def test_since_in_the_future_is_empty_and_echoed(self):
        result = self.store.call_log_stats(
            since="2027-01-01T00:00:00Z", bucket="hour", now=FIXED_NOW
        )
        self.assertEqual(result["since"], "2027-01-01T00:00:00.000Z")
        self.assertEqual(result["buckets"], [])
        self.assertEqual(result["totals"]["calls"], 0)

    def test_default_window_is_the_last_24_hours(self):
        self.add_call("open", at="2026-12-22T11:00:00.000Z")       # inside 24h
        self.add_call("open", at="2026-12-21T11:00:00.000Z")       # outside 24h
        result = self.store.call_log_stats(bucket="hour", now=FIXED_NOW)
        self.assertEqual(result["since"], "2026-12-21T12:00:00.000Z")
        self.assertEqual(result["totals"]["calls"], 1)

    def test_a_huge_window_is_capped(self):
        start = FIXED_NOW - timedelta(hours=999)
        for step in range(1000):
            self.add_call(
                "get",
                at=(start + timedelta(hours=step)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            )
        result = self.store.call_log_stats(
            since="2020-01-01T00:00:00Z", bucket="hour", now=FIXED_NOW
        )
        # clamped to the oldest bucket in a MAX_BUCKETS-wide window
        self.assertEqual(result["since"], "2026-11-21T13:00:00.000Z")
        self.assertEqual(len(result["buckets"]), MAX_BUCKETS)
        self.assertLessEqual(len(result["buckets"]), MAX_BUCKETS)

    def test_the_window_query_uses_the_time_index(self):
        plan = self.raw_query(
            "EXPLAIN QUERY PLAN SELECT strftime('%Y-%m-%dT%H:00:00Z', at) "
            "FROM call_log WHERE at >= '2026-01-01T00:00:00.000Z' GROUP BY 1"
        )
        text = " ".join(str(row[-1]) for row in plan)
        self.assertIn("call_log_at_idx", text)


class ValidationTests(StatsTestCase):
    def test_bad_bucket_is_a_typed_refusal(self):
        with self.assertRaises(InvalidEvent):
            self.access.stats(self.coord_ctx, bucket="week")
        self.assertEqual(self.stats_rows()[-1], ("stats", "refused"))

    def test_bad_since_is_a_typed_refusal(self):
        with self.assertRaises(InvalidEvent):
            self.access.stats(self.coord_ctx, since="not-a-date")
        self.assertEqual(self.stats_rows()[-1], ("stats", "refused"))


class ConfidentialityTests(StatsTestCase):
    def test_result_shape_is_exactly_the_aggregate(self):
        self.add_call("open", at="2026-12-22T11:00:00.000Z")
        result = self.store.call_log_stats(
            since="2026-12-22T10:00:00.000Z", bucket="hour", now=FIXED_NOW
        )
        self.assertEqual(set(result), {"since", "bucket", "buckets", "totals"})
        self.assertEqual(
            set(result["totals"]), {"calls", "reads", "writes", "refused", "by_tool"}
        )
        for bucket in result["buckets"]:
            self.assertEqual(set(bucket), {"at", "reads", "writes", "refused"})

    def test_no_identity_or_free_text_leaks(self):
        self.add_call(
            "open",
            at="2026-12-22T11:00:00.000Z",
            extra={
                "caller": "cal_secret_caller",
                "principal": "prn_secret_principal",
                "entity": "ent_secret_entity",
                "routine_run": "routine_secret",
                "purpose": "secret purpose text",
                "reason": "secret reason text",
            },
        )
        result = self.store.call_log_stats(
            since="2026-12-22T10:00:00.000Z", bucket="hour", now=FIXED_NOW
        )
        blob = json.dumps(result)
        for needle in (
            "cal_secret_caller",
            "prn_secret_principal",
            "ent_secret_entity",
            "routine_secret",
            "secret purpose text",
            "secret reason text",
        ):
            self.assertNotIn(needle, blob)


class ChainTests(StatsTestCase):
    def test_stats_touches_no_event_and_no_chain(self):
        event = self.open_item()
        item = event["item"]
        version_before = self.store.get_item(item)["version_token"]
        head_before = self.store.chain_head(self.entity)
        events_before = self.store.count_events(self.entity)

        self.access.stats(self.coord_ctx, since="2020-01-01T00:00:00Z")

        self.assertEqual(self.store.get_item(item)["version_token"], version_before)
        self.assertEqual(self.store.chain_head(self.entity), head_before)
        self.assertEqual(self.store.count_events(self.entity), events_before)
        self.assertTrue(self.store.verify_chain(self.entity)["ok"])


if __name__ == "__main__":
    unittest.main()
