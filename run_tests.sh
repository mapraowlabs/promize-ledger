#!/usr/bin/env bash
# Test runner for promize.ai / Commitment Ledger. stdlib only.
set -euo pipefail
cd "$(dirname "$0")"
# Pre-publish cleanliness guard: key material and (when a name list is present)
# banned operator names. A hit fails the whole run before any test executes.
#
# The real term list is kept OUTSIDE the repo (a plain tree copy or zip would
# otherwise carry the operator's names), so look for it in the export directory
# just above the repo and hand it over explicitly. Absent, the guard still runs
# its key-material checks and warns; a missing list never fails the run.
TERMS_DEFAULT="$(cd .. && pwd)/.banned-terms"
if [[ -z "${BANNED_TERMS_FILE:-}" && -z "${BANNED_TERMS:-}" ]]; then
  if [[ -f "$TERMS_DEFAULT" ]]; then
    export BANNED_TERMS_FILE="$TERMS_DEFAULT"
  else
    echo "run_tests: note: no name list at $TERMS_DEFAULT (set BANNED_TERMS_FILE" >&2
    echo "run_tests: or BANNED_TERMS); the name scan over this tree runs with" >&2
    echo "run_tests: names OFF, key-material checks still on." >&2
  fi
fi
python3 scripts/check_clean.py
exec python3 -m unittest discover -s tests -t . -v "$@"
