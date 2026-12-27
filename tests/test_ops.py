import json
import os
import sqlite3
import sys
from pathlib import Path

from ledger import ops
from ledger.errors import OpsError
from ledger.store import LedgerStore

from .util import MIGRATIONS, StoreTestCase


class BackupTests(StoreTestCase):
    def _backup(self):
        dest = self.base / "backups" / ops.backup_name()
        result = ops.backup_db(self.db_path, dest)
        return dest, result

    def test_backup_is_a_real_copy(self):
        self.open_item()
        dest, result = self._backup()
        self.assertTrue(result["ok"])
        self.assertTrue(dest.exists())
        self.assertEqual(dest.stat().st_mode & 0o777, 0o600)
        self.assertGreaterEqual(result["events"], 1)
        conn = sqlite3.connect(str(dest))
        try:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM events").fetchone()[0],
                result["events"],
            )
        finally:
            conn.close()

    def test_backup_of_a_missing_database_is_refused(self):
        with self.assertRaises(OpsError):
            ops.backup_db(self.base / "nope.db", self.base / "out.db")

    def test_latest_backup_picks_the_newest(self):
        first = self.base / "backups" / "ledger-20260101T000000.000Z.db"
        second = self.base / "backups" / "ledger-20260102T000000.000Z.db"
        ops.backup_db(self.db_path, first)
        ops.backup_db(self.db_path, second)
        os.utime(first, (1, 1))
        os.utime(second, (2, 2))
        self.assertEqual(ops.latest_backup(self.base / "backups"), second)


class VerifyBackupTests(StoreTestCase):
    def _backup(self):
        dest = self.base / "backups" / ops.backup_name()
        ops.backup_db(self.db_path, dest)
        return dest

    def test_a_valid_backup_verifies_against_the_live_database(self):
        backup = self._backup()
        result = ops.verify_backup(backup, self.db_path)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["backup_version"], result["live_version"])

    def test_a_corrupt_non_empty_file_is_refused(self):
        bad = self.base / "backups" / "ledger-corrupt.db"
        bad.parent.mkdir(parents=True, exist_ok=True)
        bad.write_bytes(b"this is not a sqlite database at all")
        result = ops.verify_backup(bad, self.db_path)
        self.assertFalse(result["ok"])
        self.assertIn("SQLite", result["error"])

    def test_a_sqlite_file_that_is_not_a_ledger_is_refused(self):
        other = self.base / "backups" / "ledger-other.db"
        other.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(other))
        try:
            conn.execute("CREATE TABLE unrelated (x)")
            conn.commit()
        finally:
            conn.close()
        result = ops.verify_backup(other, self.db_path)
        self.assertFalse(result["ok"])
        self.assertIn("schema_migrations", " ".join(result["problems"]))

    def test_a_version_mismatch_is_refused(self):
        backup = self._backup()
        conn = sqlite3.connect(str(backup))
        try:
            conn.execute("UPDATE schema_migrations SET version = version + 100")
            conn.commit()
        finally:
            conn.close()
        result = ops.verify_backup(backup, self.db_path)
        self.assertFalse(result["ok"])
        self.assertIn("migration version", " ".join(result["problems"]))

    def test_a_missing_backup_is_refused(self):
        result = ops.verify_backup(self.base / "nope" / "ledger-x.db", self.db_path)
        self.assertFalse(result["ok"])

    # -- F31: the file must be a copy of *this* ledger --------------------

    def test_a_backup_from_a_different_ledger_at_the_same_version_is_refused(self):
        self.open_item()
        other = self.base / "other" / "ledger.db"
        other.parent.mkdir(parents=True, exist_ok=True)
        store = LedgerStore.open(other, migrations_dir=MIGRATIONS)
        try:
            entity = store.create_entity("Ent C", actor="admin")
            actor = store.create_principal("Agent C", "agent", actor="admin")
            for title in ("first", "second"):
                store.append_event(
                    entity=entity,
                    actor=actor,
                    type="item.opened",
                    data={"label": "X", "title": title, "owner": actor},
                )
        finally:
            store.close()
        backup = self.base / "backups" / "ledger-other.db"
        ops.backup_db(other, backup)
        result = ops.verify_backup(backup, self.db_path)
        self.assertFalse(result["ok"])
        self.assertEqual(result["backup_version"], result["live_version"])
        self.assertFalse(result["content_matches"])
        self.assertIn("differs from the live ledger", " ".join(result["problems"]))

    def test_a_backup_with_a_different_chain_head_is_refused(self):
        self.open_item()
        backup = self.base / "backups" / "ledger-head.db"
        ops.backup_db(self.db_path, backup)
        conn = sqlite3.connect(str(backup))
        try:
            conn.execute("DROP TRIGGER events_no_update")
            conn.execute(
                "UPDATE events SET hash = 'sha256:tampered' "
                "WHERE seq = (SELECT MAX(seq) FROM events)"
            )
            conn.commit()
        finally:
            conn.close()
        result = ops.verify_backup(backup, self.db_path)
        self.assertFalse(result["ok"])
        self.assertEqual(result["backup_version"], result["live_version"])
        self.assertIn("chain head differs from the live ledger", result["problems"])

    def test_a_backup_behind_the_live_ledger_is_refused(self):
        self.open_item()
        backup = self.base / "backups" / "ledger-behind.db"
        ops.backup_db(self.db_path, backup)
        self.open_item(title="a later item")  # the live ledger moves on
        result = ops.verify_backup(backup, self.db_path)
        self.assertFalse(result["ok"])
        self.assertIn("event count differs from the live ledger", result["problems"])

    def test_an_unreadable_live_database_fails_closed(self):
        backup = self.base / "backups" / "ledger-ok.db"
        ops.backup_db(self.db_path, backup)
        broken = self.base / "broken-live.db"
        broken.write_bytes(b"this is not a sqlite database")
        result = ops.verify_backup(backup, broken)
        self.assertFalse(result["ok"])
        self.assertIn("cannot read the live ledger read-only", result["error"])

    # -- F32: the scan re-verifies the chain ------------------------------

    def test_a_backup_with_an_event_altered_below_the_head_is_refused(self):
        self.open_item()
        self.open_item(title="second item")
        backup = self.base / "backups" / "ledger-below.db"
        ops.backup_db(self.db_path, backup)
        conn = sqlite3.connect(str(backup))
        try:
            conn.execute("DROP TRIGGER events_no_update")
            conn.execute(
                "UPDATE events SET data = "
                "replace(data, 'Contractor invoice', 'tampered') "
                "WHERE seq = (SELECT MIN(seq) FROM events)"
            )
            conn.commit()
        finally:
            conn.close()
        result = ops.verify_backup(backup, self.db_path)
        self.assertFalse(result["ok"])
        # The head, entity set and count are untouched, so only the chain scan
        # can catch this: the binding alone would have passed.
        self.assertTrue(result["content_matches"])
        self.assertIn("hash mismatch", " ".join(result["problems"]))

    def test_a_backup_with_a_dropped_trigger_and_broken_prev_is_refused(self):
        self.open_item()
        self.open_item(title="second item")
        backup = self.base / "backups" / "ledger-prev.db"
        ops.backup_db(self.db_path, backup)
        conn = sqlite3.connect(str(backup))
        try:
            conn.execute("DROP TRIGGER events_no_update")
            conn.execute(
                "UPDATE events SET prev = 'sha256:bogus' "
                "WHERE seq = (SELECT MIN(seq) FROM events)"
            )
            conn.commit()
        finally:
            conn.close()
        result = ops.verify_backup(backup, self.db_path)
        self.assertFalse(result["ok"])
        self.assertIn("prev link broken", " ".join(result["problems"]))


class RestoreDrillTests(StoreTestCase):
    def test_restore_drill_passes_on_a_fresh_backup(self):
        self.open_item()
        backup = self.base / "backups" / "ledger.db"
        ops.backup_db(self.db_path, backup)
        scratch = self.base / "scratch" / "restored.db"
        result = ops.restore_drill(backup, scratch, migrations_dir=MIGRATIONS)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["chain"]["ok"])
        self.assertTrue(result["projection"]["ok"])
        self.assertTrue(scratch.exists())

    def test_restore_drill_catches_a_tampered_backup(self):
        self.open_item()
        backup = self.base / "backups" / "ledger.db"
        ops.backup_db(self.db_path, backup)
        # Simulate tampering: drop the append-only guard, then rewrite history.
        conn = sqlite3.connect(str(backup))
        try:
            conn.execute("DROP TRIGGER events_no_update")
            conn.execute("UPDATE events SET hash = 'sha256:deadbeef' WHERE seq = 1")
            conn.commit()
        finally:
            conn.close()
        scratch = self.base / "scratch" / "restored.db"
        result = ops.restore_drill(backup, scratch, migrations_dir=MIGRATIONS)
        self.assertFalse(result["ok"])
        self.assertFalse(result["chain"]["ok"])


class AnchorTests(StoreTestCase):
    def test_anchor_covers_every_entity_head(self):
        self.open_item()
        self.open_item(entity=self.entity_b)
        record = ops.compute_anchor(self.store)
        self.assertEqual(set(record["heads"]), {self.entity, self.entity_b})
        self.assertTrue(record["digest"].startswith("sha256:"))
        self.assertEqual(ops.anchor_digest(record["heads"], record["at"]), record["digest"])

    def test_write_anchor_appends_and_is_owner_only(self):
        self.open_item()
        record = ops.compute_anchor(self.store)
        path = ops.write_anchor(record, self.base / "anchors")
        ops.write_anchor(record, self.base / "anchors")
        lines = path.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 2)
        for line in lines:
            self.assertEqual(json.loads(line)["digest"], record["digest"])
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_run_anchor_reads_a_running_store_without_a_lock(self):
        self.open_item()
        record = ops.run_anchor(
            self.db_path,
            self.base / "anchors",
            migrations_dir=MIGRATIONS,
        )
        self.assertFalse(record["pushed"])
        self.assertIsNone(record["push_detail"])
        self.assertTrue(Path(record["file"]).exists())

    def test_push_hook_runs_only_when_configured(self):
        self.open_item()
        hook = f"{sys.executable} -c \"import sys; sys.stdin.read()\""
        record = ops.run_anchor(
            self.db_path,
            self.base / "anchors",
            migrations_dir=MIGRATIONS,
            push_command=hook,
        )
        self.assertTrue(record["pushed"])
        failing = ops.run_anchor(
            self.db_path,
            self.base / "anchors",
            migrations_dir=MIGRATIONS,
            push_command="exit 7",
        )
        self.assertFalse(failing["pushed"])

    def test_verify_anchor_detects_a_changed_head(self):
        self.open_item()
        record = ops.compute_anchor(self.store)
        self.assertTrue(ops.verify_anchor(record, self.store)["ok"])
        self.open_item()  # a new head moves the digest
        self.assertFalse(ops.verify_anchor(record, self.store)["ok"])
        self.assertNotEqual(
            ops.verify_anchor(record, self.store)["current_digest"], record["digest"]
        )
