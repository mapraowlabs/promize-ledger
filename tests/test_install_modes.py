"""F16: the install tree must be readable by the service user, and a dead
service must never be reported as success.

The live failure was that `cp -a` inherited the private workspace modes
(0700 dirs, 0600 files), which `chmod -R a-w` left as 0500/0400 and the
`promize` user could not read. This test reproduces the copy the installer does
without root and checks the mode-setting step.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
HELPER = REPO / "ops" / "set_tree_modes.sh"


def _mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


class InstallModeTests(unittest.TestCase):
    def test_modes_are_explicit_not_inherited(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / "repo" / "ledger"
            (src / "sub").mkdir(parents=True)
            (src / "mod.py").write_text("x = 1\n")
            (src / "sub" / "deep.py").write_text("y = 2\n")
            # the private workspace is 0700/0600
            os.chmod(src, 0o700)
            os.chmod(src / "sub", 0o700)
            os.chmod(src / "mod.py", 0o600)
            os.chmod(src / "sub" / "deep.py", 0o600)

            prefix = base / "opt" / "promize"
            prefix.mkdir(parents=True)
            dest = prefix / "ledger"
            subprocess.run(["cp", "-a", str(src), str(dest)], check=True)
            self.assertEqual(_mode(dest), 0o700, "the test did not reproduce the bug")

            subprocess.run(["bash", str(HELPER), str(prefix)], check=True)

            for directory in (dest, dest / "sub"):
                self.assertEqual(_mode(directory), 0o755)
                # group and other can traverse and read the directory
                self.assertEqual(_mode(directory) & 0o055, 0o055)
            for filename in (dest / "mod.py", dest / "sub" / "deep.py"):
                self.assertEqual(_mode(filename), 0o644)
                # a non-owner can read the file (group + other read bits)
                self.assertEqual(_mode(filename) & 0o044, 0o044)
                self.assertFalse(_mode(filename) & 0o002, "world-writable file")

    def test_setgid_and_sticky_are_cleared(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            prefix = base / "promize"
            (prefix / "keep").mkdir(parents=True)
            (prefix / "sub").mkdir()
            (prefix / "f.py").write_text("x = 1\n")
            # a pre-existing setgid and sticky directory survive a numeric chmod
            # for a non-root owner and would survive the later `a-w` too
            os.chmod(prefix, 0o2755)
            os.chmod(prefix / "sub", 0o1755)
            os.chmod(prefix / "f.py", 0o4755)
            subprocess.run(["bash", str(HELPER), str(prefix)], check=True)
            for directory in (prefix, prefix / "sub", prefix / "keep"):
                self.assertFalse(_mode(directory) & 0o7000, "a special bit survived")
                self.assertEqual(_mode(directory), 0o755)
            self.assertFalse(_mode(prefix / "f.py") & 0o7000)
            self.assertEqual(_mode(prefix / "f.py"), 0o644)

    def test_installer_applies_the_mode_step_and_the_gates(self):
        script = (REPO / "ops" / "install.sh").read_text(encoding="utf-8")
        # the explicit mode step, not an inherited mode
        self.assertIn("set_tree_modes.sh", script)
        self.assertIn("chmod -R a-w", script)
        # pre-start import gate as the service user
        self.assertIn("runuser -u", script)
        self.assertIn("import ledger, ledger.server, ledger.__main__", script)
        # readiness gate: active plus a semantic MCP probe, not a bare listener
        self.assertIn("await_ready.sh", script)
        self.assertIn("read_server_config", script)
        # the failure path prints the journal and the resolved modes
        self.assertIn(
            "journalctl -u promize-ledger.service -n 40 --no-pager", script
        )
        self.assertIn("exit 1", script)
        # the optional viewer bundle is checked explicitly and warned about, so
        # a viewer-less release is never silent; the ledger installs either way.
        # The warning points at this repo's ops/README.md and does not name the
        # web app's checkout path (a separate repository the engine clone lacks).
        self.assertIn("check_viewer_bundle", script)
        self.assertIn("npm ci && npm run build:local", script)
        self.assertIn("ops/README.md", script)
        self.assertNotIn("copy the export", script)
        self.assertNotIn("$REPO/webapp && npm ci", script)
        self.assertIn("viewer bundle: found", script)
        # M6 backup gate: an online backup before the restart, verified, and the
        # readiness failure names it
        self.assertIn("backup_gate", script)
        self.assertIn("systemctl start promize-ledger-backup.service", script)
        self.assertIn("BACKUP_FRESH_MINUTES", script)
        self.assertIn("journalctl -u promize-ledger-backup.service", script)
        self.assertIn("pre-migration backup:", script)

    def test_install_uses_the_absolute_install_template(self):
        script = (REPO / "ops" / "install.sh").read_text(encoding="utf-8")
        # the install template is what a fresh install runs with ...
        self.assertIn("config/ledger.service.toml", script)
        self.assertIn("check_install_template", script)
        # ... and the dev example is installed only as the .example reference
        self.assertIn('"$CONFDIR/ledger.toml.example"', script)
        self.assertNotIn(
            '"$REPO/config/ledger.example.toml" "$CONFDIR/ledger.toml"', script
        )
        # a live config is never clobbered
        self.assertIn('[[ ! -f "$CONFDIR/ledger.toml" ]]', script)

    def test_the_install_template_is_absolute_and_carries_a_placeholder(self):
        template = REPO / "config" / "ledger.service.toml"
        data = tomllib.loads(template.read_text(encoding="utf-8"))
        expected = {
            "store.db_path": "/var/lib/promize/ledger.db",
            "approval.key_file": "/etc/promize/approval.key",
            "anchor.dir": "/var/lib/promize/anchors",
            "backup.dir": "/var/backups/promize",
            "paths.migrations_dir": "/opt/promize/migrations",
        }
        for dotted, want in expected.items():
            section, key = dotted.split(".")
            got = data[section][key]
            self.assertTrue(got.startswith("/"), f"{dotted} must be absolute: {got!r}")
            self.assertEqual(got, want, dotted)
        # the admin gate fails closed until the operator replaces the id
        self.assertEqual(
            data["admin"]["principals"],
            ["prn_REPLACE_WITH_THE_OPERATOR_PRINCIPAL_ID"],
        )
        # the dev example stays relative; it is not an install template
        example = tomllib.loads(
            (REPO / "config" / "ledger.example.toml").read_text(encoding="utf-8")
        )
        self.assertTrue(example["store"]["db_path"].startswith("var/"))
        self.assertTrue(example["approval"]["key_file"].startswith("config/"))

    def test_helpers_are_valid_bash(self):
        for name in ("set_tree_modes.sh", "await_ready.sh"):
            subprocess.run(["bash", "-n", str(REPO / "ops" / name)], check=True)
        subprocess.run(
            [sys.executable, "-m", "py_compile", str(REPO / "ops" / "mcp_probe.py")],
            check=True,
        )


if __name__ == "__main__":
    unittest.main()
