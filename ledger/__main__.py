"""Run the promize.ai ledger engine, or open its local read-only viewer.

    python -m ledger [--config config/ledger.toml] [--host H] [--port P]
    python -m ledger view [--config PATH] [--host H] [--port P] [--open]

The MCP server is bound to loopback by default. One process owns the SQLite
file. The engine also serves its own read-only viewer as GET routes under
``/app`` on that same listener (no second process, port or snapshot). ``view``
starts nothing: it checks that the engine is up, prints the ``/app/`` URL and
exits 2 when it is not running.
"""

from __future__ import annotations

import argparse
import sys

from .access import AccessLayer
from .config import Config
from .server import McpServer
from .store import LedgerStore


def _run_server(argv) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ledger",
        description="promize.ai Commitment Ledger, a localhost HTTP MCP server",
    )
    parser.add_argument("--config", help="path to a ledger TOML config")
    parser.add_argument("--host", help="override bind host (loopback in v1)")
    parser.add_argument("--port", type=int, help="override bind port")
    args = parser.parse_args(argv)

    config = Config.load(args.config)
    store = LedgerStore.open(config.db_path, config=config)
    access = AccessLayer(store)

    host = args.host or config.server_host
    port = args.port if args.port is not None else config.server_port
    server = McpServer(access, host=host, port=port, server_name=config.server_name)

    print(f"promize.ai ledger MCP listening on {server.url}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "view":
        from .view import main as view_main

        return view_main(argv[1:])
    return _run_server(argv)


if __name__ == "__main__":
    sys.exit(main())
