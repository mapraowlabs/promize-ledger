#!/usr/bin/env bash
# Shared readiness gate (M6 observation a): promize-ledger.service must be
# active AND answer a semantic MCP `initialize` with the expected server name.
# Used by install.sh so it judges readiness the same way; a listener that is
# not this ledger does not pass.
#
#   bash ops/await_ready.sh [HOST] [PORT] [SERVER_NAME] [PYTHON]
set -euo pipefail

HOST="${1:-127.0.0.1}"
PORT="${2:-8787}"
NAME="${3:-promize-ai-ledger}"
PYTHON="${4:-/usr/bin/python3}"
HERE="$(cd "$(dirname "$0")" && pwd)"
DEADLINE=$((SECONDS + 20))

while (( SECONDS < DEADLINE )); do
  if [[ "$(systemctl is-active promize-ledger.service 2>/dev/null || true)" == "active" ]] \
     && "$PYTHON" "$HERE/mcp_probe.py" "$HOST" "$PORT" "$NAME" 2>/dev/null; then
    exit 0
  fi
  sleep 1
done
exit 1
