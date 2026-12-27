#!/usr/bin/env bash
# F16: set explicit modes on an installed code tree.
#
# `cp -a` preserves the source tree's modes. The repository workspace is
# private (0700 dirs, 0600 files), so copying it with -a once installed the
# package as dr-x------ root:root with 0400 files and the service user
# "promize" could not read its own package, so `python -m ledger` exited 1.
#
# Do not inherit: directories become 0755 and files 0644. The caller still runs
# `chmod -R a-w` afterwards, so nothing ends up writable by the service.
#
#   bash ops/set_tree_modes.sh /opt/promize
set -euo pipefail

PREFIX="${1:?usage: set_tree_modes.sh <prefix>}"

find "$PREFIX" -type d -exec chmod 0755 {} +
find "$PREFIX" -type f -exec chmod 0644 {} +

# A pre-existing setgid (or sticky) directory survives a numeric chmod for a
# non-root owner, and the later symbolic `chmod -R a-w` would leave it as
# 02655. Clear the special bits explicitly. `find -type f/-type d` never names
# a symlink, so a link is not followed.
find "$PREFIX" \( -type f -o -type d \) -exec chmod a-s {} +
find "$PREFIX" -type d -exec chmod -t {} +
