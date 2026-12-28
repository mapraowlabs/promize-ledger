"""The cleanliness guard: key material always, operator names from an explicit
list that is kept OUTSIDE the repository.

The real term list must never sit in the repo tree: it is gitignored, but a
plain tree copy or zip of the repo would still carry the operator's names. So
the guard reads ``BANNED_TERMS`` / ``BANNED_TERMS_FILE`` and ``run_tests.sh``
hands it the parent-level file. These tests run the real script against a tiny
throwaway repo, so no real term is ever written here.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "check_clean.py"

# A term that exists only inside the test's temp tree.
TERM = "acme-secret-operator"


class CheckCleanTermsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.export = Path(self._tmp.name) / "export"
        self.root = self.export / "repo"
        (self.root / "scripts").mkdir(parents=True)
        shutil.copy2(SCRIPT, self.root / "scripts" / "check_clean.py")
        (self.root / "notes.md").write_text("a harmless line\n", encoding="utf-8")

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

    def test_a_harness_name_in_commit_metadata_fails(self):
        # Metadata is invisible to the file walk, so it is checked separately.
        harness = "open" + "bot"
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(
            ["git", "-C", str(self.root), "config", "user.name", harness],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.root), "config", "user.email",
             f"{harness}@localhost"],
            check=True,
        )
        subprocess.run(["git", "-C", str(self.root), "add", "-A"], check=True)
        subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "-C", str(self.root),
             "commit", "-q", "-m", "init"],
            check=True,
        )
        proc = self.run_guard()
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("commit identity", proc.stderr)

    def test_a_harness_name_fails_even_with_no_name_list(self):
        # The term is assembled here so this test file stays clean itself.
        harness = "open" + "bot"
        (self.root / "notes.md").write_text(
            f"the {harness} harness was here\n", encoding="utf-8"
        )
        proc = self.run_guard()
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("[harness term]", proc.stderr)
        self.assertIn("notes.md:1", proc.stderr)

    def test_no_name_list_runs_key_checks_only_and_warns(self):
        proc = self.run_guard()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("name checks are OFF", proc.stderr)
        self.assertIn("name checks off", proc.stdout)

    def test_a_list_outside_the_repo_is_used_without_warning(self):
        (self.root / "notes.md").write_text(f"{TERM} was here\n", encoding="utf-8")
        terms = self.export / ".banned-terms"
        terms.write_text(f"# real list\n{TERM}\n", encoding="utf-8")
        proc = self.run_guard(BANNED_TERMS_FILE=str(terms))
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("[banned term]", proc.stderr)
        self.assertIn("notes.md:1", proc.stderr)
        self.assertNotIn("inside the repo", proc.stderr)

    def test_a_list_inside_the_repo_warns_that_a_tree_copy_leaks(self):
        (self.root / "notes.md").write_text(f"{TERM} was here\n", encoding="utf-8")
        terms = self.root / ".banned-terms"
        terms.write_text(f"{TERM}\n", encoding="utf-8")
        proc = self.run_guard(BANNED_TERMS_FILE=str(terms))
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("inside the repo", proc.stderr)
        self.assertIn("[banned term]", proc.stderr)

    def test_the_env_var_alone_works(self):
        (self.root / "notes.md").write_text(f"{TERM} was here\n", encoding="utf-8")
        proc = self.run_guard(BANNED_TERMS=TERM)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("[banned term]", proc.stderr)

    def test_a_clean_tree_passes_with_names_on(self):
        terms = self.export / ".banned-terms"
        terms.write_text(f"{TERM}\n", encoding="utf-8")
        proc = self.run_guard(BANNED_TERMS_FILE=str(terms))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("name checks on", proc.stdout)


class RepoTreesTests(unittest.TestCase):
    def test_the_real_term_list_is_not_inside_the_repo(self):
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
