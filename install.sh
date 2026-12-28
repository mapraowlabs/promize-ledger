#!/usr/bin/env bash
# promize-ledger bootstrap installer (published as the release asset
# "install.sh"). One line on a fresh Linux box with systemd:
#
#   curl -fsSL https://github.com/mapraowlabs/promize-ledger/releases/latest/download/install.sh | sudo bash
#
# It confirms Linux + systemd, re-execs through sudo when it is not root,
# downloads the matching versioned payload and its checksum from the SAME
# GitHub release, verifies the checksum and refuses on mismatch (fail closed),
# extracts to a temp dir, runs the payload's ops/install.sh, then prints the
# viewer URL and the required [admin] principals edit. Re-running updates the
# install; the payload installer is idempotent. Nothing is sent off-box: the
# only network access is the download.
#
# Overrides (mirrors, air-gapped hosts, pinned versions):
#   PROMIZE_REPO      owner/name (default mapraowlabs/promize-ledger)
#   PROMIZE_TAG       full release tag, e.g. v0.1.0 (viewer-v0.1.0 also accepted)
#   PROMIZE_VERSION   version, with or without a leading v or viewer-v, e.g. 0.1.0
#   PROMIZE_BASE_URL  release asset base URL (default GitHub for the tag)
set -euo pipefail

say() { printf 'promize-install: %s\n' "$*"; }
fail() { printf 'promize-install: ERROR: %s\n' "$*" >&2; exit 1; }

case "$(uname -s)" in
  Linux) ;;
  *) fail "this installer supports Linux only (found $(uname -s))" ;;
esac
[[ -d /run/systemd/system ]] || fail "systemd is required (no /run/systemd/system)"

if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
  self="${BASH_SOURCE[0]:-}"
  if [[ -n "$self" && -f "$self" ]]; then
    say "root is required; re-running through sudo"
    exec sudo -E bash "$(readlink -f "$self")" "$@"
  fi
  fail "root is required: run 'curl -fsSL <install.sh-url> | sudo bash'"
fi

command -v curl >/dev/null || fail "curl is required"
command -v tar >/dev/null || fail "tar is required"
if command -v sha256sum >/dev/null; then SHA_TOOL="sha256sum"
elif command -v shasum >/dev/null; then SHA_TOOL="shasum -a 256"
else fail "sha256sum (or shasum) is required"; fi

# A ledger release tag is vX.Y.Z; a viewer source pin is viewer-vX.Y.Z. Wherever
# a version is given, accept either prefix and reduce it to X.Y.Z.
strip_version() { local v="${1:-}"; v="${v#viewer-v}"; v="${v#v}"; printf '%s' "$v"; }

REPO="${PROMIZE_REPO:-mapraowlabs/promize-ledger}"
TAG="${PROMIZE_TAG:-}"
VERSION="${PROMIZE_VERSION:-}"
[[ -n "$VERSION" ]] && VERSION="$(strip_version "$VERSION")"

if [[ -n "$VERSION" && -z "$TAG" ]]; then
  TAG="v${VERSION}"
fi
if [[ -z "$TAG" ]]; then
  say "resolving the latest release of $REPO"
  TAG="$(curl -fsSL "https://api.github.com/repos/$REPO/releases/latest" 2>/dev/null \
    | grep -o '"tag_name"[[:space:]]*:[[:space:]]*"[^"]*"' | head -n1 \
    | sed -e 's/.*"tag_name"[[:space:]]*:[[:space:]]*"//' -e 's/"$//' || true)"
  [[ -n "$TAG" ]] || fail "could not resolve the latest release tag (set PROMIZE_TAG or PROMIZE_VERSION)"
fi
VERSION="${VERSION:-$(strip_version "$TAG")}"
BASE_URL="${PROMIZE_BASE_URL:-https://github.com/$REPO/releases/download/$TAG}"
TARBALL_URL="$BASE_URL/promize-ledger-$VERSION.tar.gz"
CHECKSUM_URL="$TARBALL_URL.sha256"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

say "downloading promize-ledger $VERSION from $BASE_URL"
curl -fsSL -o "$TMP/payload.tar.gz" "$TARBALL_URL" \
  || fail "could not download $TARBALL_URL"
curl -fsSL -o "$TMP/payload.tar.gz.sha256" "$CHECKSUM_URL" \
  || fail "could not download $CHECKSUM_URL"

expected="$(awk 'NF { print $1; exit }' "$TMP/payload.tar.gz.sha256")"
[[ "$expected" =~ ^[0-9a-fA-F]{64}$ ]] \
  || fail "the checksum file is malformed: $CHECKSUM_URL"
actual="$($SHA_TOOL "$TMP/payload.tar.gz" | awk '{ print $1 }')"
if [[ "$expected" != "$actual" ]]; then
  fail "checksum mismatch for promize-ledger-$VERSION.tar.gz; refusing to install"
fi
say "checksum verified: $actual"

mkdir -p "$TMP/src"
tar --no-same-owner -xzf "$TMP/payload.tar.gz" -C "$TMP/src"
SRC="$TMP/src/promize-ledger-$VERSION"
if [[ ! -d "$SRC" ]]; then
  SRC="$(find "$TMP/src" -maxdepth 1 -mindepth 1 -type d 2>/dev/null | head -n1 || true)"
fi
[[ -n "${SRC:-}" && -f "$SRC/ops/install.sh" ]] \
  || fail "the payload does not contain ops/install.sh"
[[ -d "$SRC/ledger" && -d "$SRC/migrations" ]] \
  || fail "the payload is missing the engine (ledger/ or migrations/)"

say "running the payload installer (creates the promize user, /opt/promize, /etc/promize and the units)"
bash "$SRC/ops/install.sh" "$@"

HOST="127.0.0.1"
PORT="8787"
if [[ -f /etc/promize/ledger.toml ]] && command -v python3 >/dev/null; then
  if ! read -r HOST PORT < <(python3 - /etc/promize/ledger.toml <<'PY'
import sys, tomllib
try:
    data = tomllib.loads(open(sys.argv[1], encoding="utf-8").read())
except Exception:
    raise SystemExit(0)
server = data.get("server", {})
print(server.get("host", "127.0.0.1"), int(server.get("port", 8787)))
PY
  ); then
    HOST="127.0.0.1"
    PORT="8787"
  fi
fi

cat <<EOF

promize-ledger is installed and the service is running.

  Viewer: http://$HOST:$PORT/app/
  MCP:    http://$HOST:$PORT/mcp

Required edit (admin actions stay closed until you make it):
  sudoedit /etc/promize/ledger.toml
  [admin]
  principals = ["prn_..."]   # your operator principal id
Then reload:
  sudo systemctl restart promize-ledger.service

To update later, re-run the same one-liner.
EOF
