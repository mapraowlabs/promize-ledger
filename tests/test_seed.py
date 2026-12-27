"""M8 fleet-rules seed: a TSV rule file, parsed strictly, applied once.

The seed is the recovery copy of entity `all`: an operator re-applies it
after a wipe, `open` is unique on `(entity, source)`, and a malformed row fails
the run closed. These tests pin the file format, the idempotency and the
audit actor.

The seed writes off the door as `promize-seed`, so no read receipt applies: it
is an operator action. The event chain still audits it, which is what the
`actor` assertions below check.
"""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from ledger import seed
from ledger.admin_cli import main as admin_main
from ledger.errors import InvalidEvent
from ledger.store import LedgerStore

from .util import MIGRATIONS

REPO = Path(__file__).resolve().parents[1]
SHARED = "all"


class ParseTests(unittest.TestCase):
    def test_a_full_row_parses(self):
        rows = seed.parse(
            "seed:a\tlabel-a\talpha-writer\tA title\t2026-12-31\n"
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].source, "seed:a")
        self.assertEqual(rows[0].label, "label-a")
        self.assertEqual(rows[0].owner, "alpha-writer")
        self.assertEqual(rows[0].title, "A title")
        self.assertEqual(rows[0].due, "2026-12-31")

    def test_title_and_due_may_be_empty(self):
        rows = seed.parse("seed:a\tlabel-a\talpha-writer\t\t\n")
        self.assertEqual(rows[0].title, "")
        self.assertEqual(rows[0].due, "")
        self.assertEqual(rows[0].data(), {"label": "label-a", "owner": "alpha-writer"})

    def test_comments_and_blank_lines_are_ignored(self):
        rows = seed.parse(
            "# a comment\n\n   \nseed:a\tlabel\talpha-writer\n"
        )
        self.assertEqual([r.source for r in rows], ["seed:a"])

    def test_a_row_with_too_few_columns_is_refused(self):
        with self.assertRaises(InvalidEvent) as caught:
            seed.parse("seed:a\tlabel\n")
        self.assertIn("SOURCE<TAB>LABEL<TAB>OWNER", str(caught.exception))

    def test_a_row_with_too_many_columns_is_refused(self):
        with self.assertRaises(InvalidEvent) as caught:
            seed.parse("seed:a\tlabel\talpha-writer\ttitle\tdue\textra\n")
        self.assertIn("too many columns", str(caught.exception))

    def test_an_empty_required_column_is_refused(self):
        for line in ("\tlabel\talpha-writer\n", "seed:a\t\talpha-writer\n", "seed:a\tlabel\t\n"):
            with self.assertRaises(InvalidEvent):
                seed.parse(line)

    def test_a_duplicate_source_is_refused(self):
        with self.assertRaises(InvalidEvent) as caught:
            seed.parse("seed:a\tl\talpha-writer\nseed:a\tl2\talpha-writer\n")
        self.assertIn("appears twice", str(caught.exception))

    def test_a_missing_file_is_none_not_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(seed.load(Path(tmp) / "absent.tsv"))

    def test_a_directory_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(InvalidEvent):
                seed.load(Path(tmp))


class ApplyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.db = self.base / "ledger.db"
        self.store = LedgerStore.open(self.db, migrations_dir=MIGRATIONS)
        # the reserved shared entity, id and name both `all`
        self.store.create_entity(SHARED, actor="admin", entity_id=SHARED)

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def events(self):
        conn = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True)
        try:
            return conn.execute(
                "SELECT actor, type, source, item FROM events WHERE entity = ? "
                "ORDER BY seq",
                (SHARED,),
            ).fetchall()
        finally:
            conn.close()

    def test_each_row_opens_an_item_once_under_promize_seed(self):
        rows = seed.parse("seed:a\tlabel-a\talpha-writer\tTitle\nseed:b\tlabel-b\tbeta-writer\n")
        result = seed.apply(self.store, rows, entity=SHARED)
        self.assertEqual(result["created"], ["seed:a", "seed:b"])
        self.assertEqual(result["kept"], [])
        self.assertEqual(result["actor"], "promize-seed")
        events = self.events()
        self.assertEqual(len(events), 2)
        self.assertEqual({e[0] for e in events}, {"promize-seed"})
        self.assertEqual({e[2] for e in events}, {"seed:a", "seed:b"})
        self.assertEqual({e[1] for e in events}, {"item.opened"})

    def test_a_second_apply_creates_nothing_twice(self):
        rows = seed.parse("seed:a\tlabel-a\talpha-writer\n")
        seed.apply(self.store, rows, entity=SHARED)
        again = seed.apply(self.store, rows, entity=SHARED)
        self.assertEqual(again["created"], [])
        self.assertEqual(again["kept"], ["seed:a"])
        self.assertEqual(len(self.events()), 1)

    def test_an_unknown_entity_is_refused(self):
        rows = seed.parse("seed:a\tlabel\talpha-writer\n")
        with self.assertRaises(Exception):
            seed.apply(self.store, rows, entity="not-an-entity")
        self.assertEqual(self.events(), [])

    def test_the_shared_chain_still_verifies(self):
        rows = seed.parse("seed:a\tlabel\talpha-writer\n")
        seed.apply(self.store, rows, entity=SHARED)
        self.assertTrue(self.store.verify_chain(SHARED)["ok"])


class SeedCliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.db = self.base / "ledger.db"
        store = LedgerStore.open(self.db, migrations_dir=MIGRATIONS)
        store.create_entity(SHARED, actor="admin", entity_id=SHARED)
        store.close()
        self.config = self.base / "ledger.toml"
        self.config.write_text(
            f'[store]\ndb_path = "{self.db}"\n'
            f'[paths]\nmigrations_dir = "{MIGRATIONS}"\n',
            encoding="utf-8",
        )

    def tearDown(self):
        self._tmp.cleanup()

    def run_cli(self, *args: str):
        return subprocess.run(
            [sys.executable, "-m", "ledger.admin_cli", *args],
            cwd=str(REPO),
            capture_output=True,
            text=True,
        )

    def test_it_writes_the_rows_and_exits_zero(self):
        seed_file = self.base / "rules.tsv"
        seed_file.write_text("seed:a\tlabel-a\talpha-writer\n", encoding="utf-8")
        proc = self.run_cli(
            "seed-rules",
            "--config", str(self.config),
            "--file", str(seed_file),
            "--entity", SHARED,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('"ok": true', proc.stdout)
        self.assertIn("promize-seed", proc.stdout)
        # a second run keeps the rule and creates nothing twice
        second = self.run_cli(
            "seed-rules",
            "--config", str(self.config),
            "--file", str(seed_file),
            "--entity", SHARED,
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn('"kept": [', second.stdout)
        self.assertIn('"created": []', second.stdout)

    def test_a_malformed_file_exits_non_zero(self):
        seed_file = self.base / "bad.tsv"
        seed_file.write_text("seed:a\tlabel\n", encoding="utf-8")
        proc = self.run_cli(
            "seed-rules",
            "--config", str(self.config),
            "--file", str(seed_file),
            "--entity", SHARED,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("malformed seed", proc.stderr)
        self.assertIn('"ok": false', proc.stdout)

    def test_a_missing_file_is_skipped_with_a_note(self):
        proc = self.run_cli(
            "seed-rules",
            "--config", str(self.config),
            "--file", str(self.base / "absent.tsv"),
            "--entity", SHARED,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("skipping the fleet-rules seed", proc.stderr)
        self.assertIn('"rows": 0', proc.stdout)


if __name__ == "__main__":
    unittest.main()
