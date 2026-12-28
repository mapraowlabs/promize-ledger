"""Release packaging: the one-line install path, its payload and its guards.

These tests exercise the release contract rather than grepping for it:

* the installer really refuses a corrupted payload from a ``file://`` base URL;
* ``ops/package_release.sh`` really builds a viewer payload whose tarball
  carries ``ledger/ui_dist`` and none of the cloud/Node markers;
* the engine-only payload really round-trips into a checksummed tarball;
* the release workflow only releases the ``v*`` ledger namespace and strips the
  leading ``v`` for the version.

The checksum test drives the real ``install.sh`` with only its root gate
removed (the copy pattern used by ``test_install_backup``), so the fail-closed
logic, not root, is what runs. The viewer test really runs
``npm ci && npm run build:local`` and inspects the tarball; it needs npm.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
INSTALL = REPO / "install.sh"
PACKAGE = REPO / "ops" / "package_release.sh"
WORKFLOW = REPO / ".github" / "workflows" / "release.yml"

# The same markers viewer/scripts/install-local-viewer.mjs refuses to ship.
TEXT_EXT = {".js", ".mjs", ".cjs", ".html", ".css", ".json", ".map"}
FORBIDDEN = {
    "supabase": re.compile(r"supabase", re.IGNORECASE),
    "server-only": re.compile(r"server-only"),
    "node builtin": re.compile(r"node:(crypto|fs|path|http|https|stream|os)"),
    "cdn host": re.compile(
        r"(fonts\.googleapis\.com|fonts\.gstatic\.com|cdn\.jsdelivr|unpkg\.com"
        r"|cdnjs\.cloudflare\.com)",
        re.IGNORECASE,
    ),
}


def _installer_without_root_gate(tmp: Path) -> Path:
    """A copy of install.sh with the root re-exec stripped, so the fail-closed
    path can run as an ordinary user. Only that guard is removed; every other
    line is the real installer."""
    src = INSTALL.read_text(encoding="utf-8")
    start = src.index('if [[ "${EUID')
    end = src.index("\nfi\n", start) + len("\nfi\n")
    harness = tmp / "install.sh"
    harness.write_text(src[:start] + src[end:], encoding="utf-8")
    return harness


def _make_payload(tarball: Path, version: str) -> None:
    """A minimal but structurally valid payload at the expected layout."""
    files = {
        f"promize-ledger-{version}/ops/install.sh": b"#!/usr/bin/env bash\n",
        f"promize-ledger-{version}/ledger/server.py": b"x = 1\n",
        f"promize-ledger-{version}/migrations/0001_access.sql": b"select 1;\n",
    }
    with tarfile.open(tarball, "w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


def _workflow_tags(text: str) -> list[str]:
    """The push tag patterns, parsed line by line (no YAML dependency)."""
    tags: list[str] = []
    collecting = False
    for line in text.splitlines():
        if re.match(r"\s*tags:\s*$", line):
            collecting = True
            continue
        if not collecting:
            continue
        match = re.match(r"\s*-\s*[\"']?([^\"']+?)[\"']?\s*$", line)
        if match:
            tags.append(match.group(1))
        elif line.strip():
            break
    return tags


class ReleasePackagingTests(unittest.TestCase):
    def test_scripts_exist_and_parse(self):
        for script in (INSTALL, PACKAGE):
            self.assertTrue(script.is_file(), script)
            proc = subprocess.run(
                ["bash", "-n", str(script)], capture_output=True, text=True
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(os.access(script, os.X_OK), f"{script} is not executable")

    def test_installer_refuses_a_bad_checksum_from_file_url(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            harness = _installer_without_root_gate(tmp)
            releases = tmp / "releases"
            releases.mkdir()
            tarball = releases / "promize-ledger-9.9.9.tar.gz"
            _make_payload(tarball, "9.9.9")
            checksum = releases / "promize-ledger-9.9.9.tar.gz.sha256"

            base = dict(os.environ)
            base.pop("PROMIZE_VERSION", None)
            base.update(
                PROMIZE_TAG="v9.9.9",
                PROMIZE_BASE_URL=releases.as_uri(),
            )

            # (a) a well-formed checksum that does not match the tarball
            checksum.write_text("0" * 64 + "  promize-ledger-9.9.9.tar.gz\n")
            proc = subprocess.run(
                ["bash", str(harness)], env=base, capture_output=True, text=True
            )
            combined = proc.stdout + proc.stderr
            self.assertNotEqual(proc.returncode, 0, combined)
            self.assertIn("checksum mismatch", combined)
            self.assertIn("refusing to install", combined)
            # the refusal happens before extraction or the payload installer
            self.assertNotIn("running the payload installer", combined)

            # (b) a malformed checksum file is refused too
            checksum.write_text("not-a-digest\n")
            proc = subprocess.run(
                ["bash", str(harness)], env=base, capture_output=True, text=True
            )
            combined = proc.stdout + proc.stderr
            self.assertNotEqual(proc.returncode, 0, combined)
            self.assertIn("the checksum file is malformed", combined)

    def test_installer_accepts_v_and_viewer_v_versions(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            harness = _installer_without_root_gate(tmp)
            releases = tmp / "releases"
            releases.mkdir()
            tarball = releases / "promize-ledger-9.9.9.tar.gz"
            _make_payload(tarball, "9.9.9")
            digest = hashlib.sha256(tarball.read_bytes()).hexdigest()
            (releases / tarball.name).with_suffix(tarball.suffix + ".sha256").write_text(
                f"{digest}  {tarball.name}\n"
            )
            for given in ("9.9.9", "v9.9.9", "viewer-v9.9.9"):
                with self.subTest(version=given):
                    env = dict(os.environ)
                    env.pop("PROMIZE_TAG", None)
                    env.update(
                        PROMIZE_VERSION=given,
                        PROMIZE_BASE_URL=releases.as_uri(),
                    )
                    proc = subprocess.run(
                        ["bash", str(harness)],
                        env=env,
                        capture_output=True,
                        text=True,
                    )
                    combined = proc.stdout + proc.stderr
                    self.assertEqual(proc.returncode, 0, combined)
                    self.assertIn("downloading promize-ledger 9.9.9", combined)
                    self.assertIn("checksum verified", combined)

    @unittest.skipIf(os.geteuid() == 0, "the root re-exec only runs as non-root")
    def test_installer_reexecutes_through_sudo_when_not_root(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bindir = tmp / "bin"
            bindir.mkdir()
            log = tmp / "sudo.log"
            fake_sudo = bindir / "sudo"
            fake_sudo.write_text(
                "#!/usr/bin/env bash\n"
                f'printf "%s\\n" "$*" > "{log}"\n'
                "exit 7\n"
            )
            fake_sudo.chmod(0o755)
            env = dict(
                os.environ,
                PATH=str(bindir) + os.pathsep + os.environ.get("PATH", ""),
            )
            proc = subprocess.run(
                ["bash", str(INSTALL)], env=env, capture_output=True, text=True
            )
            combined = proc.stdout + proc.stderr
            self.assertEqual(proc.returncode, 7, combined)
            self.assertIn("-E bash", log.read_text(encoding="utf-8"))
            self.assertIn("re-running through sudo", combined)
        # gates and the target UX that cannot be reached without a full install
        text = INSTALL.read_text(encoding="utf-8")
        self.assertIn("/run/systemd/system", text)
        self.assertIn("releases/download", text)
        self.assertIn("/app/", text)
        self.assertIn("[admin]", text)
        self.assertIn("principals", text)

    def test_viewer_payload_ships_the_clean_bundle(self):
        if shutil.which("npm") is None:
            self.skipTest(
                "npm not installed; the viewer payload build runs in CI"
            )
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, PROMIZE_DIST=tmp)
            env.pop("SKIP_VIEWER", None)
            proc = subprocess.run(
                ["bash", str(PACKAGE), "9.9.9"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            tarball = Path(tmp) / "promize-ledger-9.9.9.tar.gz"
            checksum = Path(tmp) / "promize-ledger-9.9.9.tar.gz.sha256"
            self.assertTrue(tarball.is_file())
            self.assertEqual(
                checksum.read_text().split()[0],
                hashlib.sha256(tarball.read_bytes()).hexdigest(),
            )

            prefix = "promize-ledger-9.9.9/"
            with tarfile.open(tarball) as tar:
                names = tar.getnames()
                self.assertIn(prefix + "ledger/ui_dist/app/index.html", names)
                self.assertIn(prefix + "ledger/server.py", names)
                # the source package and its Node build output are not shipped
                for noise in ("/viewer/", "/node_modules/", "/out/", "tsconfig"):
                    self.assertFalse(
                        any(noise in name for name in names),
                        f"{noise} leaked into the payload",
                    )
                bundle = [
                    member
                    for member in tar.getmembers()
                    if member.name.startswith(prefix + "ledger/ui_dist/")
                    and member.isfile()
                ]
                self.assertTrue(bundle)
                for member in bundle:
                    if Path(member.name).suffix not in TEXT_EXT:
                        continue
                    text = (tar.extractfile(member) or io.BytesIO()).read().decode(
                        "utf-8", "replace"
                    )
                    for label, pattern in FORBIDDEN.items():
                        self.assertNotRegex(text, pattern, f"{member.name}: {label}")

    def test_workflow_releases_only_the_ledger_namespace(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        tags = _workflow_tags(text)
        self.assertIn("v*", tags)
        # viewer-v* must be excluded: the v* glob also matches it
        self.assertIn("!viewer-v*", tags)
        self.assertNotIn("viewer-v*", tags)
        # the version is the tag with a leading v stripped
        self.assertIn("${GITHUB_REF_NAME#v}", text)
        self.assertNotIn("#viewer-v", text)
        # the uploaded assets keep their names and use the workflow token
        self.assertIn("promize-ledger-${ver}.tar.gz", text)
        self.assertIn(".sha256", text)
        self.assertIn("install.sh", text)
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
