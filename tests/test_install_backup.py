"""M6 backup gate: a live database is backed up and verified before any restart
that can apply a migration.

`ops/install.sh` restarts the service onto new code, which applies a migration.
Before that restart it must take an online backup (the same nightly unit) of a
live database, prove the accepted file is new to this run and valid, and abort
before touching the service if anything fails. A readiness failure after the
restart names the backup.

The tests drive the installer's real `backup_gate` / `enable_and_start_service`
functions with the root check stripped, a stubbed systemctl/runuser/journalctl
and a scratch config. No host state and no live ledger is touched.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from ledger.store import LedgerStore

REPO = Path(__file__).resolve().parents[1]
INSTALL = REPO / "ops" / "install.sh"
MIGRATIONS = REPO / "migrations"

# `mode` decides what the "backup unit" leaves behind:
#   none    - nothing (a planted or touched file must not be accepted)
#   copy    - a real copy of the live database under a new name (valid)
#   corrupt - a fresh, non-empty, non-SQLite file (new name, invalid)
#   hardlink- a hardlink to the live database (new name, content-identical)
SYSTEMCTL_STUB = (
    "#!/usr/bin/env bash\n"
    'printf "systemctl %s\\n" "$*" >> "$STUB_LOG"\n'
    'case "$1" in\n'
    '  is-active) echo active ;;\n'
    '  is-enabled) echo enabled ;;\n'
    "esac\n"
    'if [[ "$*" == *"backup.service"* ]]; then\n'
    '  [[ "${STUB_BACKUP_FAIL:-0}" == 1 ]] && exit 1\n'
    '  case "${STUB_BACKUP_MODE:-none}" in\n'
    '    copy) cp "$STUB_BACKUP_SRC" "$STUB_BACKUP_DIR/ledger-valid.db" ;;\n'
    '    corrupt) printf "garbage-not-sqlite" > "$STUB_BACKUP_DIR/ledger-corrupt.db" ;;\n'
    '    hardlink) ln "$STUB_BACKUP_SRC" "$STUB_BACKUP_DIR/ledger-hardlink.db" && '
    'touch "$STUB_BACKUP_DIR/ledger-hardlink.db" ;;\n'
    "  esac\n"
    "fi\n"
    "exit 0\n"
)

RUNUSER_STUB = "#!/usr/bin/env bash\nexit 0\n"
JOURNALCTL_STUB = '#!/usr/bin/env bash\necho "JOURNAL $*"\n'
AWAIT_STUB = (
    "#!/usr/bin/env bash\n"
    'printf "AWAIT %s\\n" "$*" >> "$STUB_LOG"\n'
    'exit "${STUB_AWAIT_RC:-0}"\n'
)


class BackupGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.ops = self.base / "ops"
        self.ops.mkdir(parents=True)
        src = INSTALL.read_text(encoding="utf-8")
        head = src[: src.index("# 1. dedicated OS user")]
        start = head.index('if [[ "${EUID')
        end = head.index("\nfi\n", start) + len("\nfi\n")
        head = head[:start] + head[end:]
        head = head.replace("PREFIX=/opt/promize", 'PREFIX="${TEST_PREFIX:-/opt/promize}"')
        head = head.replace("CONFDIR=/etc/promize", 'CONFDIR="${TEST_CONFDIR:-/etc/promize}"')
        self.harness = self.ops / "install_head.sh"
        self.harness.write_text(head)
        (self.ops / "await_ready.sh").write_text(AWAIT_STUB)

        self.bin = self.base / "bin"
        self.bin.mkdir()
        (self.bin / "systemctl").write_text(SYSTEMCTL_STUB)
        (self.bin / "runuser").write_text(RUNUSER_STUB)
        (self.bin / "journalctl").write_text(JOURNALCTL_STUB)
        for name in ("systemctl", "runuser", "journalctl"):
            os.chmod(self.bin / name, 0o755)

        self.log = self.base / "calls.log"
        self.confdir = self.base / "etc" / "promize"
        self.confdir.mkdir(parents=True)
        self.backup_dir = self.base / "backups"
        self.backup_dir.mkdir()
        self.db = self.base / "state" / "ledger.db"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def make_live_db(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        LedgerStore.open(path, migrations_dir=MIGRATIONS).close()

    def write_config(self, *, db_path: Path, backup_dir: Path | None = None) -> None:
        (self.confdir / "ledger.toml").write_text(
            f'[store]\ndb_path = "{db_path}"\n'
            f'[server]\nhost = "127.0.0.1"\nport = 8787\nname = "promize-ai-ledger"\n'
            f'[backup]\ndir = "{backup_dir or self.backup_dir}"\n'
        )

    def run_installer(self, *, backup_fail: bool = False, backup_mode: str = "none",
                      await_rc: str = "0", with_config: bool = True,
                      backup_dir: Path | None = None,
                      backup_src: Path | None = None
                      ) -> subprocess.CompletedProcess:
        if with_config:
            self.write_config(db_path=self.db, backup_dir=backup_dir)
        env = dict(os.environ)
        env["PATH"] = f"{self.bin}:/usr/bin:/bin"
        env["STUB_LOG"] = str(self.log)
        env["STUB_BACKUP_MODE"] = backup_mode
        env["STUB_BACKUP_SRC"] = str(backup_src or self.db)
        env["STUB_BACKUP_DIR"] = str(self.backup_dir)
        env["STUB_BACKUP_FAIL"] = "1" if backup_fail else "0"
        env["STUB_AWAIT_RC"] = await_rc
        # The installer copies code to $PREFIX; here use the repo so the real
        # `ledger.ops_cli verify-backup` runs.
        env["TEST_PREFIX"] = str(REPO)
        env["TEST_CONFDIR"] = str(self.confdir)
        script = (
            "set +e\n"
            f'source "{self.harness}"\n'
            # `source` keeps the caller's $0, so pin REPO to the scratch tree
            # that holds our `await_ready.sh` stub.
            f'REPO="{self.base}"\n'
            "enable_and_start_service\n"
            'echo "DONE:$?"\n'
        )
        return subprocess.run(
            ["bash", "-c", script], env=env, capture_output=True, text=True, timeout=60
        )

    def calls(self) -> str:
        return self.log.read_text() if self.log.exists() else ""

    # -- the optional viewer bundle ---------------------------------------

    def _run_bundle_check(self) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["PATH"] = f"{self.bin}:/usr/bin:/bin"
        env["STUB_LOG"] = str(self.log)
        env["TEST_PREFIX"] = str(REPO)
        env["TEST_CONFDIR"] = str(self.confdir)
        script = (
            "set +e\n"
            f'source "{self.harness}"\n'
            # `source` keeps the caller's $0, so pin REPO to the scratch tree.
            f'REPO="{self.base}"\n'
            "check_viewer_bundle\n"
            'echo "RC:$?"\n'
        )
        return subprocess.run(
            ["bash", "-c", script], env=env, capture_output=True, text=True, timeout=30
        )

    def test_a_missing_viewer_bundle_warns_and_still_installs(self) -> None:
        proc = self._run_bundle_check()
        # The check returns success either way: the ledger never depends on the UI.
        self.assertIn("RC:0", proc.stdout)
        self.assertIn("npm ci", proc.stderr)
        self.assertIn("npm run build:local", proc.stderr)
        self.assertIn("npm ci && npm run build:local", proc.stderr)
        self.assertIn("ops/README.md", proc.stderr)
        # The web app is a separate repository, so the warning must not name an
        # engine-side path or a copy step that only exists in that checkout.
        self.assertNotIn("copy the export", proc.stderr)
        self.assertNotIn(f"cd {self.base}/webapp", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_a_present_viewer_bundle_is_reported_and_not_warned(self) -> None:
        bundle = self.base / "ledger" / "ui_dist" / "app"
        bundle.mkdir(parents=True)
        (bundle / "index.html").write_text("<html></html>", encoding="utf-8")
        proc = self._run_bundle_check()
        self.assertIn("RC:0", proc.stdout)
        self.assertIn("viewer bundle: found", proc.stdout)
        self.assertNotIn("WARNING: no local viewer bundle", proc.stderr)

    # -- skips ------------------------------------------------------------

    def test_a_first_install_with_no_database_skips_cleanly(self):
        proc = self.run_installer()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("nothing to protect", proc.stdout)
        self.assertNotIn("backup.service", self.calls())

    def test_a_missing_config_skips_the_gate(self):
        proc = self.run_installer(with_config=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("no live ledger config", proc.stdout)

    # -- new-to-this-run binding (F27) ------------------------------------

    def test_a_planted_fresh_file_is_not_accepted(self):
        self.make_live_db(self.db)
        planted = self.backup_dir / "ledger-planted.db"
        planted.write_bytes(b"planted but fresh")
        proc = self.run_installer(backup_mode="none")
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("existed before this run", proc.stderr)
        self.assertIn("no backup new to this run", proc.stderr)
        self.assertNotIn("systemctl restart", self.calls())

    def test_an_old_file_with_mtime_touched_is_not_accepted(self):
        self.make_live_db(self.db)
        touched = self.backup_dir / "ledger-touched.db"
        touched.write_bytes(b"old content")
        os.utime(touched, None)  # mtime now, but the name existed before the run
        proc = self.run_installer(backup_mode="none")
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("existed before this run", proc.stderr)
        self.assertNotIn("systemctl restart", self.calls())

    def test_a_file_whose_name_existed_before_the_run_is_disqualified(self):
        self.make_live_db(self.db)
        # The unit writes the same name it wrote before: disqualified even though
        # its mtime is now.
        stale = self.backup_dir / "ledger-valid.db"
        stale.write_bytes(b"stale")
        proc = self.run_installer(backup_mode="copy")
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("ignoring ledger-valid.db: it existed before this run", proc.stderr)
        self.assertNotIn("systemctl restart", self.calls())

    # -- validation (F27) -------------------------------------------------

    def test_a_corrupt_new_file_is_refused(self):
        self.make_live_db(self.db)
        proc = self.run_installer(backup_mode="corrupt")
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("did not verify", proc.stderr)
        self.assertIn("JOURNAL", proc.stderr)
        self.assertNotIn("systemctl restart", self.calls())

    def test_a_valid_new_backup_passes(self):
        self.make_live_db(self.db)
        proc = self.run_installer(backup_mode="copy")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        path = str(self.backup_dir / "ledger-valid.db")
        self.assertIn(path, proc.stdout)
        calls = self.calls()
        self.assertLess(
            calls.index("start promize-ledger-backup.service"),
            calls.index("restart promize-ledger.service"),
            "the backup must happen before the restart that can migrate",
        )

    def test_a_failing_unit_aborts_before_the_restart(self):
        self.make_live_db(self.db)
        proc = self.run_installer(backup_fail=True)
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("pre-migration backup unit failed", proc.stderr)
        self.assertIn("JOURNAL", proc.stderr)
        self.assertNotIn("systemctl restart", self.calls())

    def test_a_hardlink_to_the_live_database_is_rejected(self):
        self.make_live_db(self.db)
        proc = self.run_installer(backup_mode="hardlink")
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("hard links", proc.stderr)
        self.assertIn("ledger-hardlink.db", proc.stderr)
        self.assertNotIn("systemctl restart", self.calls())
        self.assertNotIn("backup gate: verified", proc.stdout)

    def test_a_symlink_named_like_a_backup_is_still_excluded(self):
        self.make_live_db(self.db)
        link = self.backup_dir / "ledger-symlink.db"
        link.symlink_to(self.db)
        proc = self.run_installer(backup_mode="none")
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("no backup new to this run", proc.stderr)
        self.assertNotIn("backup gate: verified", proc.stdout)
        self.assertNotIn("systemctl restart", self.calls())

    def test_a_truncated_live_database_fails_closed_without_a_restart(self):
        # The live file exists but cannot be read as a ledger. Even a valid
        # new backup must not be trusted, because it cannot be compared to the
        # live database (F31).
        good = self.base / "good.db"
        self.make_live_db(good)
        self.db.parent.mkdir(parents=True, exist_ok=True)
        self.db.write_bytes(b"truncated-live-not-a-database")
        proc = self.run_installer(backup_mode="copy", backup_src=good)
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("cannot read the live ledger read-only", proc.stderr)
        self.assertNotIn("systemctl restart", self.calls())

    def test_an_unreadable_backup_dir_fails_through_the_gate(self):
        self.make_live_db(self.db)
        missing = self.base / "no-such-backups"
        proc = self.run_installer(backup_dir=missing)
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("cannot list the backup directory", proc.stderr)
        self.assertIn("journalctl -u promize-ledger-backup.service", proc.stderr)
        self.assertNotIn("systemctl restart", self.calls())

    def test_a_readiness_failure_names_the_backup(self):
        self.make_live_db(self.db)
        proc = self.run_installer(backup_mode="copy", await_rc="1")
        self.assertEqual(proc.returncode, 1, proc.stdout)
        path = str(self.backup_dir / "ledger-valid.db")
        self.assertIn(path, proc.stderr)
        self.assertIn("pre-migration backup:", proc.stderr)
        self.assertIn("not active and listening", proc.stderr)


if __name__ == "__main__":
    unittest.main()
