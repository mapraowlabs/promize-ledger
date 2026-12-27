import os
import subprocess
import sys
from pathlib import Path

from ledger import writerlock
from ledger.db import connect as db_connect
from ledger.errors import UnsafePath, WriterLocked
from ledger.store import LedgerStore

from .util import MIGRATIONS, StoreTestCase

REPO = Path(__file__).resolve().parents[1]

_OPEN_CODE = """
import sys
from ledger.store import LedgerStore
try:
    store = LedgerStore.open(sys.argv[1])
except Exception as exc:
    print(type(exc).__name__, exc)
    sys.exit(3)
print("OPEN")
store.close()
"""

_READ_CODE = """
import sys
from ledger.store import LedgerStore
store = LedgerStore.open(sys.argv[1], read_only=True)
print("CHAIN", store.verify_chain()["ok"])
store.close()
"""


def _run(code: str, db_path, *, cwd=REPO) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO) + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run(
        [sys.executable, "-c", code, str(db_path)],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


class WriterLockTests(StoreTestCase):
    def test_lock_file_is_owner_only(self):
        path = writerlock.lock_path(self.db_path)
        self.assertTrue(path.exists())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_X10_lock_file_is_owner_only_even_if_it_pre_existed(self):
        # F13: os.open(..., 0o600) does not tighten a file that already
        # existed, so the lock forces 0600 after the flock and verifies it with
        # fstat. A pre-created 0644 lock must end up 0600.
        db = (self.base / "pre-owned.db").resolve()
        path = writerlock.lock_path(db)
        path.write_bytes(b"")
        os.chmod(path, 0o644)
        self.assertEqual(path.stat().st_mode & 0o777, 0o644)
        writerlock.acquire(db)
        try:
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        finally:
            writerlock.release(db)

    def test_a_second_process_is_refused_not_corrupted(self):
        self.open_item()
        proc = _run(_OPEN_CODE, self.db_path)
        self.assertEqual(proc.returncode, 3, proc.stderr)
        self.assertIn("WriterLocked", proc.stdout)
        # The database is untouched and still verifies.
        self.assertTrue(self.store.verify_chain()["ok"])

    def test_a_second_process_can_open_after_close(self):
        self.store.close()
        proc = _run(_OPEN_CODE, self.db_path)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("OPEN", proc.stdout)

    def test_two_stores_in_one_process_share_one_lock(self):
        # In-process instances must not fight the advisory lock.
        second = LedgerStore.open(self.db_path)
        try:
            self.assertIs(second._writer_lock, self.store._writer_lock)
        finally:
            second.close()

    def test_a_reader_process_is_allowed_while_the_writer_runs(self):
        self.open_item()
        proc = _run(_READ_CODE, self.db_path)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("CHAIN True", proc.stdout)

    def test_read_only_store_takes_no_lock(self):
        reader = LedgerStore.open(self.db_path, read_only=True)
        try:
            self.assertIsNone(reader._writer_lock)
            self.assertTrue(reader.verify_chain()["ok"])
        finally:
            reader.close()


class F14F15PathSafetyTests(StoreTestCase):
    """F14 (typed refusal for an unopenable lock) and F15 (symlink defence)."""

    def test_F14_pre_existing_0400_lock_file_is_a_typed_refusal(self):
        if os.geteuid() == 0:
            self.skipTest("root bypasses the file mode")
        db = (self.base / "ro.db").resolve()
        lock = writerlock.lock_path(db)
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("old\n")
        os.chmod(lock, 0o400)
        with self.assertRaises(WriterLocked):
            writerlock.acquire(db)
        # Nothing was held, so a clean acquire after fixing the mode works.
        os.chmod(lock, 0o600)
        writerlock.acquire(db)
        writerlock.release(db)

    def test_F15_symlink_lock_is_refused_and_target_untouched(self):
        db = (self.base / "symlock.db").resolve()
        lock = writerlock.lock_path(db)
        victim = self.base / "victim-lock.txt"
        victim.write_text("KEEP\n")
        os.chmod(victim, 0o644)
        os.symlink(victim, lock)
        with self.assertRaises(WriterLocked) as caught:
            writerlock.acquire(db)
        self.assertIn("symlink", str(caught.exception))
        self.assertEqual(victim.read_text(), "KEEP\n", "the symlink target was clobbered")
        self.assertEqual(victim.stat().st_mode & 0o777, 0o644)

    def test_F15_symlink_db_is_refused_and_target_untouched(self):
        victim = self.base / "victim-db.txt"
        victim.write_text("KEEP-DB\n")
        os.chmod(victim, 0o644)
        db = (self.base / "symdb.db").resolve()
        os.symlink(victim, db)
        with self.assertRaises(UnsafePath) as caught:
            db_connect(db, self.store.config)
        self.assertIn("symlink", str(caught.exception))
        self.assertEqual(victim.read_text(), "KEEP-DB\n", "the DB target was touched")
        self.assertEqual(victim.stat().st_mode & 0o777, 0o644)

    def test_F15_a_normal_lock_still_works(self):
        db = (self.base / "normal.db").resolve()
        held = writerlock.acquire(db)
        try:
            self.assertIsNotNone(held)
            self.assertEqual(
                writerlock.lock_path(db).stat().st_mode & 0o777, 0o600
            )
        finally:
            writerlock.release(db)


class F19F21F22Tests(StoreTestCase):
    """F19 (lock released on a failed open), F21 (typed mkdir), F22 (hardlink)."""

    def test_F21_lock_parent_under_a_read_only_dir_is_typed(self):
        if os.geteuid() == 0:
            self.skipTest("root bypasses the file mode")
        ro = self.base / "ropar"
        ro.mkdir()
        db = ro / "sub" / "d.db"
        os.chmod(ro, 0o500)
        try:
            with self.assertRaises(WriterLocked):
                writerlock.acquire(db)
        finally:
            os.chmod(ro, 0o700)

    def test_F21_lock_parent_that_is_a_regular_file_is_typed(self):
        blocker = self.base / "blocker"
        blocker.write_text("not a directory\n")
        with self.assertRaises(WriterLocked):
            writerlock.acquire(blocker / "e.db")

    def test_F21_db_parent_that_is_a_regular_file_is_typed(self):
        blocker = self.base / "dbbblocker"
        blocker.write_text("not a directory\n")
        with self.assertRaises(UnsafePath):
            LedgerStore.open(blocker / "e.db", migrations_dir=MIGRATIONS)

    def test_F22_hardlink_lock_is_refused_and_target_untouched(self):
        db = (self.base / "hardlock.db").resolve()
        lock = writerlock.lock_path(db)
        lock.parent.mkdir(parents=True, exist_ok=True)
        victim = self.base / "victim-hard.txt"
        victim.write_text("KEEP\n")
        os.chmod(victim, 0o644)
        os.link(victim, lock)
        with self.assertRaises(WriterLocked) as caught:
            writerlock.acquire(db)
        self.assertIn("hard link", str(caught.exception))
        self.assertEqual(victim.read_text(), "KEEP\n", "the hardlink target was clobbered")
        self.assertEqual(victim.stat().st_mode & 0o777, 0o644)

    def test_F22_hardlink_db_is_refused_and_target_untouched(self):
        victim = self.base / "victim-harddb.txt"
        victim.write_text("KEEP-DB\n")
        os.chmod(victim, 0o644)
        db = (self.base / "harddb.db").resolve()
        os.link(victim, db)
        with self.assertRaises(UnsafePath) as caught:
            db_connect(db, self.store.config)
        self.assertIn("hard link", str(caught.exception))
        self.assertEqual(victim.read_text(), "KEEP-DB\n")
        self.assertEqual(victim.stat().st_mode & 0o777, 0o644)

    def test_F19_a_failed_open_leaves_no_lock_held_and_no_fd_growth(self):
        victim = self.base / "victim-store.txt"
        victim.write_text("KEEP\n")
        db = (self.base / "store-sym.db").resolve()
        os.symlink(victim, db)

        def fd_count():
            return len(os.listdir("/proc/self/fd"))

        before_fds = fd_count()
        before_registry = set(writerlock._registry)
        for _ in range(3):
            with self.assertRaises(UnsafePath):
                LedgerStore.open(db, migrations_dir=MIGRATIONS)
        self.assertEqual(set(writerlock._registry), before_registry, "a lock leaked")
        self.assertLessEqual(fd_count(), before_fds, "a descriptor leaked")
        self.assertEqual(victim.read_text(), "KEEP\n")

    def test_F19_a_corrupt_db_open_releases_the_lock(self):
        bad = (self.base / "corrupt.db").resolve()
        bad.write_bytes(b"not a sqlite database\n" * 20)
        before = set(writerlock._registry)
        with self.assertRaises(Exception):
            LedgerStore.open(bad, migrations_dir=MIGRATIONS)
        self.assertEqual(set(writerlock._registry), before, "a lock leaked")
        # the lock is free: a clean open of a fresh DB in the same process works
        good = LedgerStore.open(self.base / "after-corrupt.db", migrations_dir=MIGRATIONS)
        good.close()
