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
  (c) committed private names: a hashed denylist (``scripts/private_names.sha256``)
      that ships in the repo, so the gate runs on every push and in CI. It holds
      only sha256 digests, never plaintext. Missing or empty => the guard
      REFUSES (fail closed); a name gate that silently turns off is not a gate.
  (d) banned operator/company names from the external plaintext list, as belt and
      braces: env ``BANNED_TERMS`` (comma-separated), and/or env
      ``BANNED_TERMS_FILE`` (a path), and/or the legacy repo-root
      ``.banned-terms`` (gitignored).
  (e) a harness or private/banned name in commit author/committer metadata, when
      the tree is a git checkout (a release payload has no ``.git``, so it is
      skipped there). The tree walk skips ``.git``, so this is checked separately.

The committed hashed denylist is the gate CI can enforce. The external plaintext
list is the legacy belt-and-braces: it must live OUTSIDE the repository (a plain
tree copy or zip would otherwise carry the operator's names), for example in the
export directory above the repo (``../.banned-terms``), which ``run_tests.sh``
auto-detects. A missing external list no longer disables the name gate: the
committed hashed scan always runs.

The private terms are deliberately not written here, so this file stays safe to
publish alongside the code.
"""

from __future__ import annotations

import hashlib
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
    # the committed hashed denylist: it holds only digests, and files that name a
    # private term as a literal in a test carry their own temp denylist instead.
    "private_names.sha256",
}

# The committed hashed private-name denylist. It is in the repo on purpose, so
# the gate runs on every push and in GitHub CI even when no external list is
# present. Missing, empty or malformed => fail closed.
HASHED_NAME_LIST = ROOT / "scripts" / "private_names.sha256"

# Matching is exact-token, not substring, so ordinary English that merely
# contains a private term (an unrelated word that merely embeds the letters
# of a term) does not fail. Each line is split into ``[A-Za-z0-9_][A-Za-z0-9_./-]*`` tokens; each
# token and its ``. _ / -`` parts are normalised (trim surrounding separators,
# lowercase) and hashed, then compared with the denylist. This catches a name
# used as an identifier, a quoted literal or a config value.
#
# LICENSE and CODE_OF_CONDUCT.md are exempt from the token scan: they carry
# ordinary English, not the operator's names, and the gate must not fail on
# that. They are still key-scanned.
NAME_SCAN_SKIP_FILES = {"LICENSE", "CODE_OF_CONDUCT.md"}
_NAME_TOKEN_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*")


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


def _normalise_name(text: str) -> str:
    return text.strip().strip("./_-").lower()  # keep in step with the generator


def name_hashes(text: str) -> set[str]:
    """sha256 of every normalised token candidate in ``text``.

    Used both to build the committed denylist and to scan a line, so the two
    always agree on what a "term" is.
    """
    out: set[str] = set()
    for match in _NAME_TOKEN_RE.finditer(text):
        token = match.group(0)
        for part in (token, *re.split(r"[._/-]+", token)):
            part = _normalise_name(part)
            if part:
                out.add(hashlib.sha256(part.encode("utf-8")).hexdigest())
    return out


def load_hashed_names() -> tuple[set[str] | None, str | None]:
    """The committed denylist hashes, or an error string (fail closed)."""
    if not HASHED_NAME_LIST.is_file():
        return None, (
            f"the committed private-name list {HASHED_NAME_LIST.name} is "
            "missing, so the name gate cannot run"
        )
    entries: set[str] = set()
    for lineno, raw in enumerate(
        HASHED_NAME_LIST.read_text(encoding="utf-8", errors="replace").splitlines(),
        start=1,
    ):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if not re.fullmatch(r"[0-9a-f]{64}", line):
            return None, (
                f"{HASHED_NAME_LIST.name}:{lineno} is not a sha256 hex digest"
            )
        entries.add(line)
    if not entries:
        return None, (
            f"the committed private-name list {HASHED_NAME_LIST.name} is empty"
        )
    return entries, None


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


def git_identity_hits(
    lower_harness: list[str],
    lower_terms: list[str],
    name_hash_set: set[str],
) -> list[str]:
    """Harness/banned/private names in commit author and committer metadata.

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
        elif name_hash_set & name_hashes(line):
            hits.append("git metadata  [private name in commit identity]")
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
    # The committed hashed denylist is the always-on gate. Fail closed before
    # any other work when it is missing, empty or malformed.
    name_hash_set, hashed_err = load_hashed_names()
    if hashed_err is not None:
        sys.stderr.write(f"check-clean: {hashed_err}; refusing (fail closed).\n")
        return 1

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
        scan_names = Path(rel).name not in NAME_SCAN_SKIP_FILES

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

            if scan_names and (name_hash_set & name_hashes(line)):
                hits.append(f"{locate}  [private name]")

    hits.extend(git_identity_hits(lower_harness, lower_terms, name_hash_set))

    if not banned_terms:
        sys.stderr.write(
            "check-clean: note: no external plaintext list (BANNED_TERMS, "
            "BANNED_TERMS_FILE, or ../.banned-terms); the committed hashed "
            "name gate still runs.\n"
        )

    if hits:
        sys.stderr.write("check-clean: found disallowed content:\n")
        for hit in hits:
            sys.stderr.write(f"  {hit}\n")
        return 1

    external_state = "on" if banned_terms else "off"
    sys.stdout.write(
        f"check-clean: ok ({len(files)} files scanned; private-name gate on "
        f"({len(name_hash_set)} hashes); external list {external_state}).\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
