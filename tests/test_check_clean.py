"""The cleanliness guard.

Two name sources, two roles:

* the **committed hashed denylist** (``scripts/private_names.sha256``) is the
  always-on gate. It ships in the repo, so it runs on every push and in CI even
  when no external list exists. Missing, empty or malformed => the guard refuses
  (fail closed).
* the **external plaintext list** (``BANNED_TERMS`` / ``BANNED_TERMS_FILE`` /
  ``../.banned-terms``) is belt-and-braces: a floor of ordinary English must not
  depend on it.

These tests run the real script against a tiny throwaway repo, so no real term
is ever written here. The one term they use (``TERM``) exists only inside the
test's temp tree, and the harness name is assembled from parts.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "check_clean.py"

# Terms that exist only inside the test's temp tree.
TERM = "acme-secret-operator"
SINGLE = "acmewriter"
HARNESS = "open" + "bot"


def sha256_term(term: str) -> str:
    return hashlib.sha256(term.encode("utf-8")).hexdigest()


class CheckCleanTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.export = Path(self._tmp.name) / "export"
        self.root = self.export / "repo"
        (self.root / "scripts").mkdir(parents=True)
        shutil.copy2(SCRIPT, self.root / "scripts" / "check_clean.py")
        (self.root / "notes.md").write_text("a harmless line\n", encoding="utf-8")
        # A valid committed denylist, by default holding only TERM (which is
        # absent from the tree, so a clean tree passes).
        self.write_hashes([TERM])

    # -- helpers ----------------------------------------------------------

    def hashed_list(self) -> Path:
        return self.root / "scripts" / "private_names.sha256"

    def write_hashes(self, terms: list[str]) -> None:
        lines = ["# test denylist (hashes only)"] + [sha256_term(t) for t in terms]
        self.hashed_list().write_text("\n".join(lines) + "\n", encoding="utf-8")

    def run_guard(self, **env_extra: str) -> subprocess.CompletedProcess:
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("BANNED_TERMS", "BANNED_TERMS_FILE")
        }
        env.update(env_extra)
        return subprocess.run(
            [sys.executable, str(self.root / "scripts" / "check_clean.py")],
            capture_output=True,
            text=True,
            env=env,
        )

    # -- the committed hashed gate ---------------------------------------

    def test_a_private_name_in_the_tree_fails(self):
        (self.root / "notes.md").write_text(
            f"owner = '{TERM}'\n", encoding="utf-8"
        )
        proc = self.run_guard()
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("[private name]", proc.stderr)
        self.assertIn("notes.md:1", proc.stderr)

    def test_a_private_name_inside_an_identifier_fails(self):
        # A single-word term inside a compound identifier is caught through the
        # ``. _ / -`` split (the term is one of the underscore-separated parts).
        self.write_hashes([SINGLE])
        (self.root / "notes.md").write_text(
            f"self.{SINGLE}_key = 1\n", encoding="utf-8"
        )
        proc = self.run_guard()
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("[private name]", proc.stderr)

    def test_a_missing_hashed_list_fails_closed(self):
        self.hashed_list().unlink()
        proc = self.run_guard()
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("private-name list", proc.stderr.lower())
        self.assertIn("fail closed", proc.stderr.lower())
        self.assertIn("missing", proc.stderr.lower())

    def test_an_empty_hashed_list_fails_closed(self):
        self.hashed_list().write_text("# no hashes yet\n", encoding="utf-8")
        proc = self.run_guard()
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("empty", proc.stderr.lower())
        self.assertIn("fail closed", proc.stderr.lower())

    def test_a_malformed_hashed_list_fails_closed(self):
        self.hashed_list().write_text("not-a-sha256\n", encoding="utf-8")
        proc = self.run_guard()
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("sha256", proc.stderr.lower())
        self.assertIn("fail closed", proc.stderr.lower())

    def test_ordinary_english_in_license_is_exempt(self):
        # A denylisted term as ordinary English in LICENSE must not fail: the
        # token scan (not the key scan) skips LICENSE and CODE_OF_CONDUCT.md.
        self.write_hashes([TERM])
        (self.root / "LICENSE").write_text(
            f"tangible {TERM} property\n", encoding="utf-8"
        )
        (self.root / "CODE_OF_CONDUCT.md").write_text(
            f"no {TERM} attacks\n", encoding="utf-8"
        )
        proc = self.run_guard()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("private-name gate on", proc.stdout)

    def test_a_clean_tree_passes(self):
        proc = self.run_guard()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("private-name gate on", proc.stdout)

    # -- harness names (always on, independent of any list) --------------

    def test_a_harness_name_fails(self):
        (self.root / "notes.md").write_text(
            f"the {HARNESS} harness was here\n", encoding="utf-8"
        )
        proc = self.run_guard()
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("[harness term]", proc.stderr)
        self.assertIn("notes.md:1", proc.stderr)

    def test_a_harness_name_fails_even_with_no_external_list(self):
        (self.root / "notes.md").write_text(
            f"the {HARNESS} harness was here\n", encoding="utf-8"
        )
        proc = self.run_guard()
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("[harness term]", proc.stderr)

    # -- commit metadata --------------------------------------------------

    def _init_repo(self, name: str, email: str) -> None:
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(
            ["git", "-C", str(self.root), "config", "user.name", name], check=True
        )
        subprocess.run(
            ["git", "-C", str(self.root), "config", "user.email", email], check=True
        )
        subprocess.run(["git", "-C", str(self.root), "add", "-A"], check=True)
        subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "-C", str(self.root),
             "commit", "-q", "-m", "init"],
            check=True,
        )

    def test_a_harness_name_in_commit_metadata_fails(self):
        self._init_repo(HARNESS, f"{HARNESS}@localhost")
        proc = self.run_guard()
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("commit identity", proc.stderr)

    def test_a_private_name_in_commit_metadata_fails(self):
        self._init_repo(TERM, "dev@localhost")
        proc = self.run_guard()
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("commit identity", proc.stderr)

    # -- the external plaintext list (belt and braces) -------------------

    def test_an_external_list_still_catches_a_term(self):
        (self.root / "notes.md").write_text(f"{TERM} was here\n", encoding="utf-8")
        # the committed gate holds an unrelated term, so only the external list
        # can catch this one.
        self.write_hashes(["some-other-term"])
        terms = self.export / ".banned-terms"
        terms.write_text(f"# real list\n{TERM}\n", encoding="utf-8")
        proc = self.run_guard(BANNED_TERMS_FILE=str(terms))
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("[banned term]", proc.stderr)
        self.assertIn("notes.md:1", proc.stderr)

    def test_an_external_list_inside_the_repo_warns(self):
        (self.root / "notes.md").write_text(f"{TERM} was here\n", encoding="utf-8")
        self.write_hashes(["some-other-term"])
        terms = self.root / ".banned-terms"
        terms.write_text(f"{TERM}\n", encoding="utf-8")
        proc = self.run_guard(BANNED_TERMS_FILE=str(terms))
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("inside the repo", proc.stderr)
        self.assertIn("[banned term]", proc.stderr)

    def test_the_env_var_alone_works(self):
        (self.root / "notes.md").write_text(f"{TERM} was here\n", encoding="utf-8")
        self.write_hashes(["some-other-term"])
        proc = self.run_guard(BANNED_TERMS=TERM)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("[banned term]", proc.stderr)

    def test_a_clean_tree_passes_with_both_gates_on(self):
        self.write_hashes([TERM])
        terms = self.export / ".banned-terms"
        terms.write_text(f"{TERM}\n", encoding="utf-8")
        proc = self.run_guard(BANNED_TERMS_FILE=str(terms))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("private-name gate on", proc.stdout)
        self.assertIn("external list on", proc.stdout)


class RepoTreesTests(unittest.TestCase):
    def test_the_committed_hashed_list_exists_and_is_hashes_only(self):
        path = REPO / "scripts" / "private_names.sha256"
        self.assertTrue(path.is_file(), "the always-on gate needs its denylist")
        entries = [
            line.strip()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.assertTrue(entries, "the committed denylist must not be empty")
        for entry in entries:
            self.assertRegex(entry, r"^[0-9a-f]{64}$")

    def test_the_real_plaintext_list_is_not_inside_the_repo(self):
        self.assertFalse(
            (REPO / ".banned-terms").exists(),
            "the real term list must live outside the repo (a tree copy leaks it)",
        )

    def test_the_format_example_is_committed(self):
        example = REPO / ".banned-terms.example"
        self.assertTrue(example.is_file())
        self.assertIn("BANNED_TERMS_FILE", example.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
