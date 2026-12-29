"""M7 trial report: the week's numbers, read-only.

The metrics are the trial-report contract and nothing else. The tests build a known
pattern of calls through the access layer (so the log is real, not seeded) and
check the aggregate: read-first and write-without-read runs, a stale-write
refusal, items per state, transitions per day, recorded opens per principal per
entity and each entity's chain result.

The read-only promise is asserted directly: the report must open a ``mode=ro``
connection, must never use ``LedgerStore.open``, and must work while the live
store already holds the single-writer lock.
"""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

from ledger import trial_report
from ledger.access import AccessLayer
from ledger.errors import StaleWrite
from ledger.ops_cli import main as ops_cli_main

from .util import MIGRATIONS, StoreTestCase

REPO = Path(__file__).resolve().parents[1]


class ReportTestCase(StoreTestCase):
    def setUp(self):
        super().setUp()
        self.set_read_receipt(True)
        self.access = AccessLayer(self.store)
        self.access.grant_role(self.actor, self.entity, "writer", actor="admin")
        self.key, self.secret = self.access.mint_key(
            self.actor, self.entity, "writer", actor="admin"
        )
        self.other = self.access.create_principal("Agent B", "agent", actor="admin")
        self.access.grant_role(self.other, self.entity, "writer", actor="admin")
        self.other_key, self.other_secret = self.access.mint_key(
            self.other, self.entity, "writer", actor="admin"
        )

    def ctx(self, secret):
        return self.access.authenticate(secret)

    def report(self, shadow=None):
        result = trial_report.build(self.db_path, config=self.store.config, shadow=shadow)
        self.assertTrue(result["ok"], result)
        return result

    def known_pattern(self):
        """A read-first run, a write-without-read run, and a stale refusal."""
        # principal A: read, then write (read-first run r1)
        self.access.list_open_page(self.ctx(self.secret), routine_run="r1")
        opened = self.access.open_item(
            self.ctx(self.secret),
            {"label": "Invoice 1", "owner": self.actor},
            routine_run="r1",
        )
        # principal B: a write with no read is refused, then it reads and
        # writes: the refused write is not a successful one, so r2's first
        # successful write follows its read.
        with self.assertRaises(Exception):
            self.access.open_item(
                self.ctx(self.other_secret),
                {"label": "Invoice 2", "owner": self.other},
                routine_run="r2",
            )
        self.access.list_open_page(self.ctx(self.other_secret), routine_run="r2")
        self.access.open_item(
            self.ctx(self.other_secret),
            {"label": "Invoice 2", "owner": self.other},
            routine_run="r2",
        )
        # principal A: a stale write refused as StaleWrite (run r3, no write)
        item = self.store.get_item(opened["item"])
        self.access.list_open_page(self.ctx(self.secret), routine_run="r3")
        with self.assertRaises(StaleWrite):
            self.access.transition(
                self.ctx(self.secret),
                opened["item"],
                "item.owner_set",
                {"owner": self.other},
                "bogus-version",
                routine_run="r3",
            )
        # principal A: the honest gap the report exists to expose. The receipt
        # comes from a call with no routine_run, so run r4 writes with no read
        # logged under r4: not read-first.
        self.access.list_open_page(self.ctx(self.secret))
        self.access.open_item(
            self.ctx(self.secret),
            {"label": "Invoice 3", "owner": self.actor},
            routine_run="r4",
        )
        return item


class ReportEngineTests(ReportTestCase):
    def test_every_metric_reflects_the_known_pattern(self):
        self.known_pattern()
        result = self.report(shadow={"Agent A": 2})
        markdown = result["markdown"]

        reads = trial_report.reads_before_writes(
            trial_report._connect(self.db_path, self.store.config, read_only=True)
        )
        # r1 reads then writes; r2's refused write is not a successful write,
        # so its first successful write follows its read; r3 has no successful
        # write at all; r4 writes with no read under that run.
        self.assertEqual(reads["runs_with_writes"], 3, reads)
        self.assertIn("Runs with writes: **3**", markdown)
        self.assertIn("Read before the first write: **2/3", markdown)

        runs = {r["routine_run"]: r for r in reads["runs"]}
        self.assertTrue(runs["r1"]["read_first"])
        self.assertTrue(runs["r2"]["read_first"])
        self.assertFalse(runs["r4"]["read_first"], "r4 wrote without a read in it")
        self.assertIsNone(runs["r3"]["read_first"], "r3 has no successful write")

        self.assertIn("StaleWrite", markdown)
        # items per state, with entity names, not ids
        self.assertIn("## 3. Items and transitions", markdown)
        self.assertIn("| Ent A | open | 3 |", markdown)
        # transitions per day
        self.assertIn("## 4. Recorded promises", markdown)
        # recorded opens per principal per entity
        self.assertIn("| Ent A | Agent A | 2 |", markdown)
        self.assertIn("| Ent A | Agent B | 1 |", markdown)
        # the shadow comparison column
        self.assertIn("| 2 | yes |", markdown)
        # chain result per entity
        self.assertIn("| Ent A | 3 |", markdown)
        self.assertIn("Every entity's chain verifies", markdown)

    def test_a_list_items_read_counts_as_read_first(self):
        # The gate accepts `list_items` as a receipt, so the metric that measures
        # the gate must count it (Alpha Writer's feedback).
        self.access.list_items_page(self.ctx(self.secret), routine_run="r9")
        self.access.open_item(
            self.ctx(self.secret),
            {"label": "Invoice 9", "owner": self.actor},
            routine_run="r9",
        )
        reads = trial_report.reads_before_writes(
            trial_report._connect(self.db_path, self.store.config, read_only=True)
        )
        runs = {r["routine_run"]: r for r in reads["runs"]}
        self.assertTrue(runs["r9"]["read_first"], runs["r9"])

    def test_a_nameless_shadow_entry_is_recorded_only(self):
        self.known_pattern()
        markdown = self.report()["markdown"]
        self.assertIn("| Ent A | Agent A | 2 | - | - |", markdown)

    def test_a_shadow_mismatch_is_marked(self):
        self.known_pattern()
        markdown = self.report(shadow={"Agent A": 5})["markdown"]
        self.assertIn("| 5 | no |", markdown)

    def test_the_report_is_read_only(self):
        self.known_pattern()
        calls = []
        real = trial_report._connect

        def guarded(db_path, config, *, read_only=False):
            calls.append(read_only)
            return real(db_path, config, read_only=read_only)

        trial_report._connect = guarded
        try:
            result = trial_report.build(self.db_path, config=self.store.config)
        finally:
            trial_report._connect = real
        self.assertTrue(result["ok"], result)
        self.assertEqual(calls, [True], "the report did not open read-only")

    def test_it_never_uses_the_store_class(self):
        self.known_pattern()
        from ledger.store import LedgerStore

        real = LedgerStore.open

        def refused(*args, **kwargs):  # pragma: no cover - must not be called
            raise AssertionError("the trial report opened a LedgerStore")

        LedgerStore.open = classmethod(lambda cls, *a, **k: refused())
        try:
            result = trial_report.build(self.db_path, config=self.store.config)
        finally:
            LedgerStore.open = real
        self.assertTrue(result["ok"], result)

    def test_it_works_while_the_single_writer_holds_the_lock(self):
        # StoreTestCase keeps the writer store open, so the lock is held.
        result = trial_report.build(self.db_path, config=self.store.config)
        self.assertTrue(result["ok"], result)

    def test_an_empty_ledger_renders_without_failing(self):
        empty = self.base / "empty.db"
        from ledger.store import LedgerStore

        store = LedgerStore.open(empty, migrations_dir=MIGRATIONS)
        store.close()
        result = trial_report.build(empty)
        self.assertTrue(result["ok"], result)
        self.assertIn("Runs with writes: **0**", result["markdown"])
        self.assertIn("_(none)_", result["markdown"])

    def test_a_missing_database_is_a_typed_failure(self):
        result = trial_report.build(self.base / "nope.db")
        self.assertFalse(result["ok"])
        self.assertIn("does not exist", result["error"])

    def test_write_puts_the_markdown_on_disk(self):
        self.known_pattern()
        dest = self.base / "reports" / "week.md"
        result = trial_report.write(self.db_path, dest, config=self.store.config)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["path"], str(dest))
        self.assertGreater(result["bytes"], 0)
        self.assertIn("# promize.ai fleet trial report", dest.read_text())


class SharedReportTests(ReportTestCase):
    """M8: the report separates shared-rule reads from own-entity reads."""

    def setUp(self):
        super().setUp()
        self.store.create_entity("all", actor="admin", entity_id="all")
        self.set_read_receipt(True, require_shared=True)

    def test_shared_read_before_write_and_shared_reads_per_day(self):
        # run r1: the shared read comes from an earlier call with no run, so r1
        # writes without a shared read inside it; the own-entity read is first.
        self.access.list_open_page(self.ctx(self.secret), scope="all")
        self.access.list_open_page(self.ctx(self.secret), routine_run="r1")
        self.access.open_item(
            self.ctx(self.secret),
            {"label": "Invoice", "owner": self.actor},
            routine_run="r1",
        )
        # run r2: the shared read is inside the run, so it is shared-read-first
        self.access.list_open_page(self.ctx(self.secret), scope="all", routine_run="r2")
        self.access.list_open_page(self.ctx(self.secret), routine_run="r2")
        self.access.open_item(
            self.ctx(self.secret),
            {"label": "Invoice 2", "owner": self.actor},
            routine_run="r2",
        )
        result = trial_report.build(self.db_path, config=self.store.config)
        self.assertTrue(result["ok"], result)
        markdown = result["markdown"]

        conn = trial_report._connect(self.db_path, self.store.config, read_only=True)
        try:
            reads = trial_report.reads_before_writes(conn, shared="all")
            per_day = trial_report.shared_reads_per_day(conn, shared="all")
        finally:
            conn.close()
        self.assertEqual(reads["runs_with_writes"], 2, reads)
        self.assertEqual(reads["runs_with_shared_read_first"], 1, reads)
        runs = {r["routine_run"]: r for r in reads["runs"]}
        self.assertFalse(runs["r1"]["shared_first"])
        self.assertTrue(runs["r2"]["shared_first"])
        self.assertTrue(runs["r1"]["read_first"])
        self.assertEqual(len(per_day), 1)
        self.assertEqual(per_day[0]["shared_reads"], 2)
        self.assertEqual(per_day[0]["principal"], "Agent A")

        self.assertIn("Shared rules read before a write", markdown)
        self.assertIn("Shared rules read before the first write: **1/2", markdown)
        self.assertIn("### Shared reads per principal per day", markdown)
        self.assertIn("| Agent A |", markdown)
        self.assertIn("shared read (all) first", markdown)
        # the per-day fallback counts every successful read, shared ones
        # included; the shared table above is the breakdown
        from datetime import datetime, timezone

        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        self.assertIn(f"| Agent A | {day} | 4 | 2 | 0 |", markdown)


class ReportCliTests(ReportTestCase):
    def _config_file(self) -> Path:
        path = self.base / "ledger.toml"
        path.write_text(
            f'[store]\ndb_path = "{self.db_path}"\n'
            f'[paths]\nmigrations_dir = "{MIGRATIONS}"\n',
            encoding="utf-8",
        )
        return path

    def test_the_cli_writes_the_report_and_prints_json(self):
        self.known_pattern()
        dest = self.base / "out" / "week.md"
        shadow = self.base / "shadow.tsv"
        shadow.write_text("# principal\tmade\nAgent A\t2\n", encoding="utf-8")
        code = ops_cli_main(
            [
                "trial-report",
                "--config", str(self._config_file()),
                "--dest", str(dest),
                "--shadow", str(shadow),
            ]
        )
        self.assertEqual(code, 0)
        self.assertTrue(dest.exists())
        self.assertIn("| 2 | yes |", dest.read_text())

    def test_the_cli_reports_a_failure_for_a_missing_database(self):
        config = self.base / "other.toml"
        config.write_text(
            f'[store]\ndb_path = "{self.base / "missing.db"}"\n', encoding="utf-8"
        )
        proc = subprocess.run(
            [
                sys.executable, "-m", "ledger.ops_cli", "trial-report",
                "--config", str(config), "--dest", str(self.base / "x" / "r.md"),
            ],
            cwd=str(REPO),
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("does not exist", proc.stdout)
        self.assertFalse((self.base / "x" / "r.md").exists())


if __name__ == "__main__":
    unittest.main()
