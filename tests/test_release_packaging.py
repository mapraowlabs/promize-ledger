"""Release packaging: the one-line install path, its payload and its guards.

These tests pin the release contract the bootstrap installer relies on: the
payload carries the engine and the prebuilt viewer, the checksum file matches
the tarball, the installer is fail-closed on a checksum mismatch, and the
release workflow uploads the tarball, its checksum and install.sh. No network
and no Node are used; the payload test runs the packager with --skip-viewer.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
INSTALL = REPO / "install.sh"
PACKAGE = REPO / "ops" / "package_release.sh"
WORKFLOW = REPO / ".github" / "workflows" / "release.yml"


class ReleasePackagingTests(unittest.TestCase):
    def test_scripts_exist_and_parse(self):
        for script in (INSTALL, PACKAGE):
            self.assertTrue(script.is_file(), script)
            proc = subprocess.run(
                ["bash", "-n", str(script)], capture_output=True, text=True
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(os.access(script, os.X_OK), f"{script} is not executable")

    def test_installer_is_fail_closed_and_same_release(self):
        text = INSTALL.read_text(encoding="utf-8")
        # same release: the tarball and its checksum share one base URL
        self.assertIn("TARBALL_URL", text)
        self.assertIn("CHECKSUM_URL", text)
        self.assertIn("releases/download", text)
        self.assertIn(".sha256", text)
        # fail closed on a mismatch, and never install a viewer-less payload
        self.assertIn("checksum mismatch", text)
        self.assertIn("refusing to install", text)
        self.assertIn("the checksum file is malformed", text)
        # host gates and the required root re-exec
        self.assertIn("/run/systemd/system", text)
        self.assertIn("sudo -E bash", text)
        # the target UX: end on the /app URL and the [admin] principals edit
        self.assertIn("/app/", text)
        self.assertIn("[admin]", text)
        self.assertIn("principals", text)

    def test_package_script_builds_viewer_and_writes_checksum(self):
        text = PACKAGE.read_text(encoding="utf-8")
        self.assertIn("build:local", text)
        self.assertIn("ui_dist", text)
        self.assertIn("sha256sum", text)
        self.assertIn(".sha256", text)
        self.assertIn("--skip-viewer", text)

    def test_workflow_triggers_and_uploads_assets(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("viewer-v*", text)
        self.assertIn("package_release.sh", text)
        self.assertIn("install.sh", text)
        self.assertIn(".tar.gz", text)
        self.assertIn(".sha256", text)
        self.assertIn("github.token", text)
        self.assertIn("contents: write", text)

    def test_engine_only_payload_round_trips(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, PROMIZE_DIST=tmp, SKIP_VIEWER="1")
            proc = subprocess.run(
                ["bash", str(PACKAGE), "9.9.9"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            tarball = Path(tmp) / "promize-ledger-9.9.9.tar.gz"
            checksum = Path(tmp) / "promize-ledger-9.9.9.tar.gz.sha256"
            self.assertTrue(tarball.is_file())
            self.assertTrue(checksum.is_file())
            digest = hashlib.sha256(tarball.read_bytes()).hexdigest()
            self.assertEqual(checksum.read_text().split()[0], digest)
            with tarfile.open(tarball) as tar:
                names = tar.getnames()
            self.assertIn("promize-ledger-9.9.9/ledger/server.py", names)
            self.assertIn("promize-ledger-9.9.9/ops/install.sh", names)
            self.assertIn("promize-ledger-9.9.9/migrations/0001_access.sql", names)
            self.assertIn("promize-ledger-9.9.9/README.md", names)
            self.assertIn("promize-ledger-9.9.9/LICENSE", names)
            self.assertFalse(any("__pycache__" in name for name in names))
            self.assertFalse(any(name.startswith("promize-ledger-9.9.9/.git") for name in names))


if __name__ == "__main__":
    unittest.main()
