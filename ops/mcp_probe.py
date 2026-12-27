#!/usr/bin/env python3
"""Semantic readiness probe for the promize.ai MCP server (M6 observation a).

Sends exactly one JSON-RPC ``initialize`` over HTTP and passes only if the
response names this server. A plain TCP listener, a different service on the
port, or an HTTP error does not pass.

    python3 ops/mcp_probe.py [HOST] [PORT] [EXPECTED_SERVER_NAME]

Exit codes: 0 ready, 1 not reachable, 3 reachable but the wrong server.
"""

from __future__ import annotations

import json
import sys
import urllib.request

PROTOCOL_VERSION = "2025-06-18"


def main(argv: list[str]) -> int:
    host = argv[1] if len(argv) > 1 else "127.0.0.1"
    port = argv[2] if len(argv) > 2 else "8787"
    want = argv[3] if len(argv) > 3 else "promize-ai-ledger"
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "promize readiness gate", "version": "1"},
            },
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        f"http://{host}:{port}/mcp",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception:  # noqa: BLE001 - any transport failure means not ready
        return 1
    if not isinstance(payload, dict):
        return 3
    result = payload.get("result") or {}
    if not isinstance(result, dict):
        return 3
    name = (result.get("serverInfo") or {}).get("name")
    return 0 if name == want else 3


if __name__ == "__main__":
    sys.exit(main(sys.argv))
