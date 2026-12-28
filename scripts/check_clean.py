#!/usr/bin/env python3
"""Repo-cleanliness guard (stdlib only).

Runs before the test suite (`run_tests.sh`) and on demand. It walks the
repository and exits 1, printing ``file:line``, when it finds:

  (a) key material: ledger ``pzk_`` keys, PEM private-key blocks, JWTs,
      Supabase secret/publishable keys, 32-byte base64 secret assignments,
      and an email / long-digit-run rule.
  (b) harness/platform names: the ledger is harness-agnostic, so a host
      platform's name is never allowed in the tree. These are not secrets, so
      the list lives here in the repo and is checked on every run (the guard
      skips itself, so naming the term in this constant is not a match).
  (c) banned operator/company names, read ONLY from:
        - env ``BANNED_TERMS`` (comma-separated), and/or
        - env ``BANNED_TERMS_FILE`` (a path to the term list), and/or
        - the legacy location ``.banned-terms`` at the repo root (gitignored).
  (d) a harness or banned name in commit author/committer metadata, when the
      tree is a git checkout (a release payload has no ``.git``, so it is
      skipped there). The tree walk skips ``.git``, so this is checked
      separately.

The real term list is deliberately kept OUTSIDE the repository: a plain tree
copy or zip of the repo would otherwise carry the operator's names. The
recommended home is the export directory above the repo (e.g.
``../.banned-terms``) or any private path passed in ``BANNED_TERMS_FILE``.
``run_tests.sh`` auto-detects ``../.banned-terms`` and exports it that way.

If no name source exists, only the key-material checks run and a warning is
printed; a missing name list never fails the run.

The banned terms are deliberately not hardcoded here, so this file stays safe
to publish alongside the code.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SELF = (ROOT / "scripts" / "check_clean.py").resolve()

# Directories that are build output, dependencies, or VCS metadata.
SKIP_DIRS = {
    "node_modules",
    ".next",
    ".git",
    "out",
    "build",
    "dist",
    # the installed local-viewer static bundle (gitignored build output)
    "ui_dist",
    "coverage",
    ".vercel",
    ".wrangler",
    ".turbo",
    ".cache",
    "__pycache__",
}

# Harness/platform names that must never appear: the ledger is harness-agnostic.
# These are not operator secrets, so they live in the repo and are always
# enforced. Each term is assembled from parts so this guard does not itself
# carry the name into a release; the script also skips itself when scanning.
HARNESS_TERMS = ("open" + "bot",)

# Files that are generated, lockfiles, or the local name list itself.
SKIP_FILES = {
    "package-lock.json",
    "npm-shrinkwrap.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "tsconfig.tsbuildinfo",
    ".eslintcache",
    ".banned-terms",
    ".banned-terms.example",
}


def is_skipped_file(name: str) -> bool:
    if name in SKIP_FILES:
        return True
    if name.endswith(".lock"):
        return True
    # Local env files hold real secrets but are never committed.
    if name == ".env.example":
        return False
    if name == ".env" or name.startswith(".env."):
        return True
    return False


# (a) Key-material rules. The match value is never printed, only its label.
KEY_RULES = [
    ("ledger key (pzk_)", re.compile(r"\bpzk_[A-Za-z0-9_-]{16,}\b")),
    ("PEM private key block", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----")),
    ("JWT", re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("supabase secret key", re.compile(r"\bsb_secret_[A-Za-z0-9_-]{10,}\b")),
    ("supabase publishable key", re.compile(r"\bsb_publishable_[A-Za-z0-9_-]{10,}\b")),
    (
        "supabase key assignment",
        re.compile(
            r"(?:SUPABASE[_-]?[A-Z]*(?:SERVICE[_-]?ROLE|ANON)[_-]?KEY)\s*[:=]\s*[\"']?eyJ[A-Za-z0-9_.-]{20,}",
            re.IGNORECASE,
        ),
    ),
    (
        "32-byte base64 secret assignment",
        re.compile(
            r"(?:SECRET|KEY|TOKEN|PASSWORD|PASSWD|SALT|NONCE|IV)\s*[:=]\s*[\"']?[A-Za-z0-9+/]{43}=[\"']?",
            re.IGNORECASE,
        ),
    ),
    (
        "email or long digit run",
        re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|\b\d{13,}\b"),
    ),
]


def terms_file() -> Path | None:
    """The term list to read, or None.

    ``BANNED_TERMS_FILE`` wins (an explicit path, inside or outside the repo),
    then the legacy repo-root ``.banned-terms``. A listed file that lives inside
    the repository is gitignored but still leaks into a plain tree copy, so the
    run warns about it instead of staying silent.
    """
    explicit = os.environ.get("BANNED_TERMS_FILE")
    if explicit:
        chosen = Path(explicit).expanduser()
        try:
            inside = chosen.resolve().is_relative_to(ROOT)
        except (OSError, ValueError):
            inside = False
        if inside:
            sys.stderr.write(
                f"check-clean: warning: {explicit} is inside the repo; a plain "
                "tree copy or zip would carry the real names. Keep the term "
                "list outside the repo.\n"
            )
        return chosen
    legacy = ROOT / ".banned-terms"
    return legacy if legacy.exists() else None


def load_banned_terms() -> list[str]:
    terms: set[str] = set()

    from_env = os.environ.get("BANNED_TERMS")
    if from_env:
        for raw in from_env.split(","):
            term = raw.strip()
            if term:
                terms.add(term)

    path = terms_file()
    if path is not None and path.exists():
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = re.sub(r"#.*$", "", raw).strip()
            if not line:
                continue
            for part in line.split(","):
                term = part.strip()
                if term:
                    terms.add(term)

    return sorted(terms)


def git_identity_hits(lower_harness: list[str], lower_terms: list[str]) -> list[str]:
    """Harness/banned names in commit author and committer metadata.

    Skipped when the tree is not a git checkout (for example a release
    payload), and tolerant of git being absent.
    """
    if not (ROOT / ".git").exists():
        return []
    try:
        proc = subprocess.run(
            ["git", "-C", str(ROOT), "log", "--all",
             "--format=%an%x1f%ae%x1f%cn%x1f%ce"],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    hits: list[str] = []
    for line in proc.stdout.splitlines():
        low = line.lower()
        if any(term in low for term in lower_harness):
            hits.append("git metadata  [harness term in commit identity]")
        elif any(term in low for term in lower_terms):
            hits.append("git metadata  [banned term in commit identity]")
    return hits


def walk(directory: Path, files: list[Path]) -> None:
    for entry in sorted(os.scandir(directory), key=lambda e: e.name):
        if entry.is_dir(follow_symlinks=False):
            if entry.name in SKIP_DIRS:
                continue
            walk(Path(entry.path), files)
        elif entry.is_file(follow_symlinks=False):
            full = Path(entry.path).resolve()
            if full == SELF:
                continue
            if is_skipped_file(entry.name):
                continue
            files.append(full)


def looks_binary(data: bytes) -> bool:
    return b"\x00" in data[:8000]


def main() -> int:
    banned_terms = load_banned_terms()
    lower_terms = [t.lower() for t in banned_terms]
    lower_harness = [t.lower() for t in HARNESS_TERMS]

    files: list[Path] = []
    walk(ROOT, files)

    hits: list[str] = []

    for full in files:
        try:
            data = full.read_bytes()
        except OSError:
            continue
        if looks_binary(data):
            continue
        text = data.decode("utf-8", errors="replace")
        rel = full.relative_to(ROOT).as_posix()

        for i, line in enumerate(text.splitlines(), start=1):
            locate = f"{rel}:{i}"
            lower = line.lower()

            for label, rule in KEY_RULES:
                if rule.search(line):
                    hits.append(f"{locate}  [key material: {label}]")
                    break

            if any(term in lower for term in lower_harness):
                hits.append(f"{locate}  [harness term]")

            if lower_terms and any(term in lower for term in lower_terms):
                hits.append(f"{locate}  [banned term]")

    hits.extend(git_identity_hits(lower_harness, lower_terms))

    if not banned_terms:
        sys.stderr.write(
            "check-clean: no name list (BANNED_TERMS, BANNED_TERMS_FILE, or "
            "../.banned-terms); name checks are OFF, running key-material "
            "checks only.\n"
        )

    if hits:
        sys.stderr.write("check-clean: found disallowed content:\n")
        for hit in hits:
            sys.stderr.write(f"  {hit}\n")
        return 1

    name_state = "on" if banned_terms else "off"
    sys.stdout.write(
        f"check-clean: ok ({len(files)} files scanned; name checks {name_state}).\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
