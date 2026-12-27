"""M6 observation (a): the readiness probe is semantic, not a bare listener.

It sends a real JSON-RPC `initialize` and passes only when the response names
this server, so any other service that happens to hold the port fails.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import unittest
from pathlib import Path

from ledger.access import AccessLayer
from ledger.server import McpServer

from .util import StoreTestCase

REPO = Path(__file__).resolve().parents[1]
PROBE = REPO / "ops" / "mcp_probe.py"


class McpProbeTests(StoreTestCase):
    def setUp(self):
        super().setUp()
        self.access = AccessLayer(self.store)
        self.server = McpServer(self.access, host="127.0.0.1", port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        super().tearDown()

    def _probe(self, port, name="promize-ai-ledger"):
        return subprocess.run(
            [sys.executable, str(PROBE), "127.0.0.1", str(port), name],
            capture_output=True,
            text=True,
            timeout=15,
        )

    def test_probe_passes_only_on_the_real_server(self):
        proc = self._probe(self.server.port)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_probe_rejects_the_wrong_server_name(self):
        proc = self._probe(self.server.port, name="some-other-mcp")
        self.assertEqual(proc.returncode, 3, proc.stderr)

    def test_probe_reports_an_unreachable_port(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        proc = self._probe(port)
        self.assertEqual(proc.returncode, 1, proc.stderr)


if __name__ == "__main__":
    unittest.main()
