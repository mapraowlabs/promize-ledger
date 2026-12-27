import sqlite3
import tempfile
import unittest
from pathlib import Path

from ledger.errors import MigrationError
from ledger.migrations import apply_migrations, current_version
from ledger.store import LedgerStore

from .util import MIGRATIONS


class MigrationTests(unittest.TestCase):
    def test_full_migrations_apply_and_tables_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "ledger.db"
            LedgerStore.open(db, migrations_dir=MIGRATIONS)

            conn = sqlite3.connect(str(db))
            conn.row_factory = sqlite3.Row
            try:
                versions = [
                    r["version"]
                    for r in conn.execute(
                        "SELECT version FROM schema_migrations ORDER BY version"
                    )
                ]
                self.assertEqual(versions, [1, 2, 3, 4, 5, 6])
                names = {
                    r[0]
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )
                }
                for table in (
                    "events",
                    "items",
                    "event_items",
                    "entities",
                    "principals",
                    "keys",
                    "call_log",
                    "admin_audit",
                    "schema_migrations",
                ):
                    self.assertIn(table, names)
                self.assertEqual(current_version(conn), 6)
            finally:
                conn.close()

    def test_second_apply_is_a_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "ledger.db"
            store = LedgerStore.open(db, migrations_dir=MIGRATIONS)
            self.assertEqual(store.migrate(), [])

    def test_changed_applied_migration_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            mig_dir = tmp_path / "migrations"
            mig_dir.mkdir()
            migration = mig_dir / "0001_first.sql"
            migration.write_text("CREATE TABLE t1 (x INTEGER);\n", encoding="utf-8")

            db = tmp_path / "ledger.db"
            store = LedgerStore.open(db, migrations_dir=mig_dir)

            migration.write_text(
                "CREATE TABLE t1 (x INTEGER, y INTEGER);\n", encoding="utf-8"
            )
            with self.assertRaises(MigrationError):
                store.migrate()

    def test_failed_migration_leaves_no_version_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            mig_dir = tmp_path / "migrations"
            mig_dir.mkdir()
            (mig_dir / "0001_ok.sql").write_text(
                "CREATE TABLE good (x INTEGER);\n", encoding="utf-8"
            )
            (mig_dir / "0002_bad.sql").write_text(
                "CREATE TABLE bad (x INTEGER);\nTHIS IS NOT SQL;\n", encoding="utf-8"
            )
            db = tmp_path / "ledger.db"
            conn = sqlite3.connect(str(db))
            conn.row_factory = sqlite3.Row
            try:
                with self.assertRaises(MigrationError):
                    apply_migrations(conn, mig_dir)
                versions = [
                    r["version"]
                    for r in conn.execute(
                        "SELECT version FROM schema_migrations ORDER BY version"
                    )
                ]
                self.assertEqual(versions, [1])
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
