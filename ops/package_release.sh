#!/usr/bin/env bash
# Build the promize-ledger release payload (engine + prebuilt local viewer).
#
#   ops/package_release.sh [VERSION] [--skip-viewer]
#
# VERSION is the release version without the tag prefix (e.g. 0.1.0). It
# defaults to $PROMIZE_VERSION, then a ledger release tag `v*` (a `viewer-v*`
# source pin is excluded), then ledger/__init__.py. The script builds the viewer
# bundle from viewer/ with
# `npm ci && npm run build:local` (unless --skip-viewer / SKIP_VIEWER=1),
# assembles dist/promize-ledger-<ver>/, writes the tarball and its .sha256 and
# prints the paths and sizes.
#
# The engine stays Python-only; the viewer is a static payload, so an end user
# needs no Node. The tarball is built reproducibly (sorted entries, numeric
# owner, fixed mtime) when SOURCE_DATE_EPOCH is set.
#
# Environment:
#   PROMIZE_DIST       output directory (default <repo>/dist)
#   PROMIZE_VERSION    version when no positional VERSION is given
#   SKIP_VIEWER        "1" to build an engine-only payload (no Node)
#   SOURCE_DATE_EPOCH  reproducible tarball timestamp
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
DIST="${PROMIZE_DIST:-$REPO/dist}"
SKIP_VIEWER="${SKIP_VIEWER:-0}"
VERSION=""

usage() { echo "usage: $0 [VERSION] [--skip-viewer]" >&2; }

for arg in "$@"; do
  case "$arg" in
    --skip-viewer) SKIP_VIEWER=1 ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "unknown option: $arg" >&2; usage; exit 2 ;;
    *) VERSION="$arg" ;;
  esac
done

if [[ -z "$VERSION" ]]; then
  VERSION="${PROMIZE_VERSION:-}"
fi
if [[ -z "$VERSION" ]]; then
  tag="$(git -C "$REPO" describe --tags --abbrev=0 --match 'v*' --exclude 'viewer-v*' 2>/dev/null || true)"
  [[ -n "$tag" ]] && VERSION="${tag#v}"
fi
if [[ -z "$VERSION" ]]; then
  VERSION="$(python3 - "$REPO/ledger/__init__.py" <<'PY'
import re, sys
text = open(sys.argv[1], encoding="utf-8").read()
match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
print(match.group(1) if match else "")
PY
)"
fi
[[ -n "$VERSION" ]] || { echo "ERROR: could not determine a version; pass one" >&2; exit 1; }
# accept a version given with a leading v or viewer-v
VERSION="${VERSION#viewer-v}"
VERSION="${VERSION#v}"

command -v python3 >/dev/null || { echo "ERROR: python3 is required" >&2; exit 1; }
command -v tar >/dev/null || { echo "ERROR: tar is required" >&2; exit 1; }
if command -v sha256sum >/dev/null; then SHA_TOOL=(sha256sum)
elif command -v shasum >/dev/null; then SHA_TOOL=(shasum -a 256)
else echo "ERROR: sha256sum (or shasum) is required" >&2; exit 1
fi

# 1. viewer bundle: a prebuilt static payload, never committed and never needed
#    at install time. The engine installs without it either way.
if [[ "$SKIP_VIEWER" == "1" ]]; then
  echo "package: --skip-viewer: not building the viewer bundle"
else
  command -v npm >/dev/null || {
    echo "ERROR: npm is required to build the viewer (or pass --skip-viewer)" >&2
    exit 1
  }
  echo "package: building the local viewer bundle (cd viewer && npm ci && npm run build:local)"
  ( cd "$REPO/viewer" && npm ci && npm run build:local )
fi
if [[ ! -f "$REPO/ledger/ui_dist/app/index.html" ]]; then
  echo "WARNING: no viewer bundle at ledger/ui_dist/app/index.html;" >&2
  echo "WARNING: this payload ships the engine and /mcp but not the /app viewer" >&2
fi

# 2. stage the payload under promize-ledger-<ver>/
STAGE="$DIST/promize-ledger-$VERSION"
rm -rf "$STAGE"
mkdir -p "$STAGE"

copy() {
  local rel="$1"
  [[ -e "$REPO/$rel" ]] || { echo "ERROR: missing $rel" >&2; exit 1; }
  mkdir -p "$STAGE/$(dirname "$rel")"
  cp -a "$REPO/$rel" "$STAGE/$rel"
}

for rel in \
  ledger migrations ops config tests scripts docs \
  README.md LICENSE CONTRIBUTING.md SECURITY.md CODE_OF_CONDUCT.md \
  run_tests.sh Makefile pyproject.toml; do
  copy "$rel"
done

# 3. prune build/VCS noise so the payload is clean
find "$STAGE" -type d -name __pycache__ -prune -exec rm -rf {} +
find "$STAGE" -type f -name '*.pyc' -delete
rm -f "$STAGE/.banned-terms" "$STAGE/scripts/.banned-terms"

# 4. tarball: sorted, numeric owner, fixed mtime for reproducibility
MTIME="${SOURCE_DATE_EPOCH:-$(git -C "$REPO" log -1 --format=%ct 2>/dev/null || date +%s)}"
TARBALL="$DIST/promize-ledger-$VERSION.tar.gz"
tar --sort=name --owner=0 --group=0 --numeric-owner --mtime="@$MTIME" \
    -czf "$TARBALL" -C "$DIST" "promize-ledger-$VERSION"

# 5. checksum next to the tarball, basename-only, so the installer reads one digest
( cd "$DIST" && "${SHA_TOOL[@]}" "promize-ledger-$VERSION.tar.gz" \
    > "promize-ledger-$VERSION.tar.gz.sha256" )

echo
echo "package: version  $VERSION"
echo "package: tarball  $TARBALL ($(du -h -- "$TARBALL" | cut -f1))"
echo "package: checksum $TARBALL.sha256"
cat "$TARBALL.sha256"
