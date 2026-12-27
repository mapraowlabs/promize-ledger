"""The ledger's own built-in viewer: a prebuilt static bundle under ``/app``.

The engine already owns its database, so the viewer is **not** a second
server: it is a set of GET routes served from the same loopback HTTP listener
as ``/mcp`` (default ``127.0.0.1:8787``). There is no second process, no second
port, no snapshot copy and no temp directory. Those routes answer with a
prebuilt web bundle (React/Tailwind, built by the ``viewer/`` package's
``build:local`` target) found in ``ledger/ui_dist/``. The engine never renders HTML itself and
never touches the store for a page; the bundle reads a read-only JSON API
under ``/api/``, which is the one place a viewer request may read the ledger.

The local viewer uses the **same paths as the hosted cloud app**, so only the
host differs: the app lives at ``/app`` and its sub-paths, its hashed assets
under ``/_next``, and the read-only JSON under ``/api``. Static files are
served generally: any GET path (except ``/api``) is resolved inside the bundle
directory and served when a file is there, so the app's other top-level asset
directories such as ``/brand`` work without an engine change. ``/`` redirects
to ``/app/``. The only other route on this listener stays ``/mcp``.

Access follows the machine, not a key: the door checks the peer address on
every viewer request and returns 403 for anything that is not loopback
(``127.0.0.1``/``::1``). There is no login, no session and no secret.

If the bundle is not installed, ``/app`` still answers with a plain, readable
message that says so and how to build it. It never raises, never returns a
stack trace and never returns a 500 for a missing bundle.

``python -m ledger view`` starts nothing. It checks that the service is up,
prints the ``/app/`` URL, optionally opens it with the platform opener, and
exits 2 with a clear message when the service is not running.
"""

from __future__ import annotations

import argparse
import json
import logging
import mimetypes
import re
import sys
import webbrowser
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, unquote
from urllib.request import urlopen

from . import __version__, ops
from .config import Config

#: Where the viewer package's ``build:local`` output is installed. Relative to this
#: package, so the bundle travels with the engine and needs no config.
UI_DIST_DIRNAME = "ui_dist"

#: The viewer's URL prefixes on the engine's listener.
APP_PREFIX = "/app"
NEXT_PREFIX = "/_next"
API_PREFIX = "/api"

#: Candidate locations of the single-page app shell, in order. A Next.js static
#: export with ``trailingSlash`` puts it at ``app/index.html``; without it, at
#: ``app.html``. The root ``index.html`` is the last fallback so a bundle built
#: with the app at the root still works.
_SHELL_CANDIDATES = ("app/index.html", "app.html", "index.html")

#: Explicit content types for the extensions a bundled web app ships. Python's
#: stdlib table is inconsistent for a few of these (``.js`` especially), so the
#: ones that matter are pinned here.
_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".cjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".map": "application/json; charset=utf-8",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".wasm": "application/wasm",
}

#: A content hash of 8+ hex characters somewhere in the filename (``-`` or
#: ``.`` on both sides). Such a file is safe to cache forever: a change makes a
#: new name. Everything else gets a short cache so an upgrade is seen quickly.
_HASHED_NAME = re.compile(r"[.\-][0-9a-fA-F]{8,}[.\-]")

#: The bundle/API contract version this engine implements. The viewer reads it
#: from ``/api/meta`` and compares it with the version its bundle was built
#: against, so a stale bundle and a newer engine are visible instead of silently
#: wrong. Keep this in step with ``docs/local-viewer-api.md``.
API_VERSION = 1


def default_ui_dist_dir() -> Path:
    return Path(__file__).resolve().parent / UI_DIST_DIRNAME


@dataclass
class ViewContext:
    """What a viewer request needs: the live store, its config and bind details.

    ``store`` and ``config`` are read by the read-only JSON API under ``/api``;
    the static bundle path does not touch them.
    """

    config: Config
    store: object
    bind_host: str = "127.0.0.1"
    bind_port: int = 8787
    ui_dist_dir: Path = field(default_factory=default_ui_dist_dir)


# --------------------------------------------------------------- plain pages


def _forbidden_page() -> bytes:
    """A 403 body that names no path and leaks nothing."""
    return (
        b"<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        b"<title>Forbidden</title></head><body>"
        b"<h1>403 Forbidden</h1>"
        b"<p>The ledger viewer is reachable from loopback only.</p>"
        b"</body></html>"
    )


def server_error_page() -> bytes:
    """A 500 body that never echoes a path, an exception or the live data."""
    return (
        b"<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        b"<title>Error</title></head><body>"
        b"<h1>500 Internal Server Error</h1>"
        b"<p>The ledger page could not be rendered. Nothing was changed.</p>"
        b"</body></html>"
    )


def not_found_page() -> bytes:
    """A 404 body that does not reflect the requested path."""
    return (
        b"<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        b"<title>Not found</title></head><body>"
        b"<h1>404 Not found</h1>"
        b"<p>There is no viewer asset at that address.</p>"
        b"</body></html>"
    )


#: The page names the build command and points at ``ops/README.md``. The viewer
#: source is the ``viewer/`` package in this repository, so the page names that
#: package; its ``build:local`` installs the bundle into ``ledger/ui_dist/`` with
#: no separate copy step. No absolute paths and no exception text.
_MISSING_BUNDLE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>Viewer not installed</title></head><body>
<h1>Viewer assets are not installed</h1>
<p>This ledger was installed without the prebuilt local viewer bundle, so
<code>/app</code> has nothing to serve. The engine and <code>/mcp</code> are
unaffected.</p>
<p>The viewer is built from the <code>viewer/</code> package in this repository.
From the repository root, run:</p>
<pre><code>cd viewer &amp;&amp; npm ci &amp;&amp; npm run build:local</code></pre>
<p>That command installs the bundle into <code>ledger/ui_dist/</code>, where this
engine looks for it; there is no separate copy step. See <code>ops/README.md</code>
in this repository for the install and release details, then reload this
page.</p>
</body></html>
""".encode("utf-8")


def _content_type(name: str) -> str:
    suffix = PurePosixPath(name).suffix.lower()
    if suffix in _CONTENT_TYPES:
        return _CONTENT_TYPES[suffix]
    guessed, _ = mimetypes.guess_type(name)
    return guessed or "application/octet-stream"


def _cache_control(name: str) -> str:
    suffix = PurePosixPath(name).suffix.lower()
    if suffix in (".html", ".htm"):
        # Never cache the entry point; a stale shell hides a new release.
        return "no-cache"
    if _HASHED_NAME.search(name):
        return "public, max-age=31536000, immutable"
    return "public, max-age=3600"


# ------------------------------------------------------------- static bundle


def _safe_segments(rel: str) -> list[str] | None:
    """Split a decoded, bundle-relative path into safe segments, or ``None``.

    Rejects a NUL byte, a backslash (an alternate separator on other systems)
    and a ``..`` segment. Empty and ``.`` segments are dropped, so no directory
    listing is ever produced.
    """
    if "\x00" in rel or "\\" in rel:
        return None
    segments: list[str] = []
    for segment in rel.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            return None
        segments.append(segment)
    return segments


def _file_within(dist: Path, segments: list[str]) -> Path | None:
    """Resolve ``segments`` under ``dist`` to a real file, or ``None``.

    A symlink that leaves the tree is refused. The path is resolved before the
    containment check, so ``..`` and symlinks cannot escape.
    """
    if not segments:
        return None
    candidate = dist.joinpath(*segments)
    try:
        real = candidate.resolve()
        real.relative_to(dist)
    except (OSError, ValueError):
        return None
    return real if real.is_file() else None


def _bundle_shell(dist: Path) -> Path | None:
    """The app's single-page entry inside ``dist``, or ``None`` if absent."""
    for rel in _SHELL_CANDIDATES:
        found = _file_within(dist, rel.split("/"))
        if found is not None:
            return found
    return None


def _find_bundle_file(dist: Path, segments: list[str]) -> Path | None:
    """Find a real file for a bundle-relative path.

    Tries the exact path, then ``<path>.html`` (a Next.js export without
    ``trailingSlash``), then ``<path>/index.html`` (with ``trailingSlash``).
    """
    if not segments:
        return None
    candidates = (
        segments,
        segments[:-1] + [segments[-1] + ".html"],
        segments + ["index.html"],
    )
    for candidate in candidates:
        found = _file_within(dist, candidate)
        if found is not None:
            return found
    return None


def _read_file(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def serve_bundle(ctx: ViewContext, raw_path: str) -> tuple[int, bytes, str, str]:
    """Serve one static-bundle request (any non-API GET path).

    Returns ``(status, body, content_type, cache_control)``. A request for a
    real file gets that file; an extensionless ``/app`` route that is not a file
    gets the bundle's single-page entry; a request for a missing asset is a 404.
    If no bundle is installed, ``/app`` gets a plain readable message that says
    how to build one. This never raises and never returns a 500 for a missing or
    partial bundle.
    """
    plain = "text/html; charset=utf-8"
    dist = Path(ctx.ui_dist_dir)
    try:
        dist_real = dist.resolve()
    except OSError:
        dist_real = None
    shell = _bundle_shell(dist_real) if dist_real is not None else None
    if shell is None:
        # No bundle installed. The app route explains how to build one; any
        # other viewer path is simply absent.
        if raw_path == APP_PREFIX or raw_path.startswith(APP_PREFIX + "/"):
            return 200, _MISSING_BUNDLE, plain, "no-store"
        return 404, not_found_page(), plain, "no-store"

    rel = raw_path.lstrip("/")
    try:
        decoded = unquote(rel, errors="strict")
    except (UnicodeDecodeError, ValueError):
        return 404, not_found_page(), plain, "no-store"
    segments = _safe_segments(decoded)
    if segments is None:
        return 404, not_found_page(), plain, "no-store"

    found = _find_bundle_file(dist_real, segments)
    if found is None and (raw_path == APP_PREFIX or raw_path.startswith(APP_PREFIX + "/")):
        # An extensionless app route (a client-side route) gets the shell; a
        # name with an extension is a missing asset and stays a 404.
        if "." not in decoded.rsplit("/", 1)[-1]:
            found = shell
    if found is None:
        return 404, not_found_page(), plain, "no-store"

    body = _read_file(found)
    if body is None:
        return 500, server_error_page(), plain, "no-store"
    return 200, body, _content_type(found.name), _cache_control(found.name)


# ------------------------------------------------------------- read-only API
#
# The exact contract is ``docs/local-viewer-api.md``. Every
# endpoint below is SELECT-only through the store helpers: it never calls the
# access layer, so it writes no row, no ``call_log`` row and no audit row. The
# door in ``server.py`` enforces loopback before dispatch, so no endpoint reads
# a header, a cookie or a key.


def _now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _json_response(payload, status: int = 200) -> tuple[int, bytes, str, str]:
    body = json.dumps(payload, default=str, separators=(",", ":")).encode("utf-8")
    return status, body, "application/json; charset=utf-8", "no-store"


def _error(code: str, message: str, status: int) -> tuple[int, bytes, str, str]:
    return _json_response({"error": {"code": code, "message": message}}, status=status)


class _ApiError(Exception):
    """A typed API refusal; ``serve_api`` turns it into the error envelope."""

    def __init__(self, code: str, message: str, status: int) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _first(params: dict, name: str):
    """The first value of a repeated query parameter, or ``None``."""
    values = params.get(name)
    return values[0] if values else None


def _int_param(params: dict, name: str, default, lo: int, hi: int | None = None):
    """Parse an integer query parameter, returning ``(value, error_message)``."""
    raw = _first(params, name)
    if raw is None:
        return default, None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None, f"{name} must be an integer"
    if value < lo:
        return None, f"{name} must be at least {lo}"
    if hi is not None and value > hi:
        return None, f"{name} must be between {lo} and {hi}"
    return value, None


def _resolve_entity(store, ref):
    """Resolve an entity ref to its id, returning ``(id, error_message)``."""
    if ref is None:
        return None, None
    resolved = store.resolve_entity_ref(ref)
    if resolved is None:
        return None, "unknown or revoked entity"
    return resolved, None


def _event_public(event: dict) -> dict:
    """One event without the chain internals (``prev``/``hash``/``v``/``idem``)."""
    return {
        "seq": event["seq"],
        "id": event["id"],
        "at": event["at"],
        "entity": event["entity"],
        "item": event["item"],
        "actor": event["actor"],
        "type": event["type"],
        "data": event["data"],
        "source": event["source"],
        "approval": event["approval"],
    }


def _pending_public(event: dict) -> dict:
    """One pending approval event, without chain internals or the token."""
    return {
        "seq": event["seq"],
        "id": event["id"],
        "at": event["at"],
        "entity": event["entity"],
        "item": event["item"],
        "actor": event["actor"],
        "type": event["type"],
        "data": event["data"],
    }


def _api_meta(ctx: ViewContext) -> dict:
    store = ctx.store
    counts = store.item_counts_by_entity()
    return {
        "api_version": API_VERSION,
        "viewer": "local",
        "read_only": True,
        "scope": "all entities",
        "entities": store.list_entities(),
        "counts": {
            "open": sum(c.get("open", 0) for c in counts.values()),
            "closed": sum(c.get("closed", 0) for c in counts.values()),
            "total": sum(c.get("total", 0) for c in counts.values()),
            "events": store.count_events(),
        },
        # The running engine's own version and the ledger file it reads, both
        # shown read-only by the local Settings install panel. This is the one
        # response that carries a filesystem path (the operator's own database).
        "engine_version": __version__,
        "database_path": str(ctx.config.db_path),
        "generated_at": _now_iso(),
    }


def _api_items(ctx: ViewContext, params: dict) -> dict:
    store = ctx.store
    status = _first(params, "status") or "open"
    if status not in ("open", "closed", "all"):
        raise _ApiError("bad_request", "status must be open, closed or all", 400)
    entity, err = _resolve_entity(store, _first(params, "entity"))
    if err:
        raise _ApiError("bad_request", err, 400)
    after = _first(params, "after")
    limit, err = _int_param(params, "limit", 100, 1, 500)
    if err:
        raise _ApiError("bad_request", err, 400)
    status_filter = {"open": "open", "closed": "closed", "all": None}[status]
    rows = store.list_items_page(
        entity=entity, status=status_filter, after=after, limit=limit + 1
    )
    truncated = len(rows) > limit
    page = rows[:limit]
    return {
        "status": status,
        "limit": limit,
        "items": page,
        "next_cursor": page[-1]["item"] if truncated and page else None,
        "truncated": truncated,
    }


def _api_item(ctx: ViewContext, item_id: str, params: dict) -> dict:
    store = ctx.store
    item = store.get_item(item_id)
    if item is None:
        raise _ApiError("not_found", "item not found", 404)
    events_limit, err = _int_param(params, "events_limit", 100, 1, 500)
    if err:
        raise _ApiError("bad_request", err, 400)
    rows = store.list_events(item=item_id, limit=events_limit + 1)
    truncated = len(rows) > events_limit
    return {
        "item": item,
        "events": [_event_public(e) for e in rows[:events_limit]],
        "truncated": truncated,
    }


def _api_entities(ctx: ViewContext) -> dict:
    store = ctx.store
    counts = store.item_counts_by_entity()
    entities = []
    for row in store.list_entities_detail():
        entity = row["entity"]
        count = counts.get(entity, {})
        head = store.chain_head(entity)
        entities.append(
            {
                "entity": entity,
                "name": row["name"],
                "policy": row["policy"],
                "created_at": row["created_at"],
                "revoked_at": row["revoked_at"],
                "open": int(count.get("open", 0)),
                "closed": int(count.get("closed", 0)),
                "total": int(count.get("total", 0)),
                "chain_head": head or None,
            }
        )
    return {"entities": entities, "generated_at": _now_iso()}


def _api_chain(ctx: ViewContext, params: dict) -> dict:
    store = ctx.store
    entity, err = _resolve_entity(store, _first(params, "entity"))
    if err:
        raise _ApiError("bad_request", err, 400)
    report = store.verify_chain(entity)
    problems = report.get("problems", [])
    payload = {
        "ok": report["ok"],
        "checked": report["checked"],
        "entities": report["entities"],
        "problems": problems[:50],
        "generated_at": _now_iso(),
    }
    if len(problems) > 50:
        payload["problems_truncated"] = True
    return payload


def _api_approvals(ctx: ViewContext, params: dict) -> dict:
    store = ctx.store
    entity, err = _resolve_entity(store, _first(params, "entity"))
    if err:
        raise _ApiError("bad_request", err, 400)
    return {
        "pending": [_pending_public(e) for e in store.pending_approvals(entity)],
        "history": store.approval_history(entity),
        "problems": [],
        "generated_at": _now_iso(),
    }


def _api_backups(ctx: ViewContext) -> dict:
    """The newest backup, its chain and whether it matches this ledger.

    The shape is exactly ``docs/local-viewer-api.md``: no filesystem
    path is ever returned, the backup opens ``immutable=1``, the live ledger is
    compared read-only, and nothing is written. A missing backup is a fact
    about the install (HTTP 200, ``ok: false``), not a bad request. ``reason``
    is a fixed sentence from the closed set, never ``verify_backup``'s error
    string or an ``access`` f-string, both of which embed absolute paths.
    """
    store = ctx.store
    config = store.config
    empty = {
        "ok": False,
        "backup": None,
        "chain": None,
        "verified": None,
        "reason": "no backup found",
        "generated_at": _now_iso(),
    }
    backup_dir = config.backup_dir
    try:
        latest = ops.latest_backup(backup_dir) if backup_dir else None
    except OSError:
        latest = None
    if latest is None:
        return empty
    try:
        status = ops.backup_status(latest, config.db_path, immutable_backup=True)
    except Exception as exc:  # a backup that cannot be read is not a server error
        logging.warning("backup could not be read: %s", type(exc).__name__)
        empty["reason"] = "backup could not be read"
        return empty
    backup = status.get("backup") or {}
    verified = status.get("verified") or None
    if verified is not None:
        problems = verified.get("problems") or []
        if len(problems) > 50:
            verified["problems"] = problems[:50]
            verified["problems_truncated"] = True
    ok = bool(status.get("ok"))
    return {
        "ok": ok,
        "backup": {
            "name": backup.get("name"),
            "at": backup.get("at"),
            "bytes": backup.get("bytes"),
        },
        "chain": status.get("chain"),
        "verified": verified,
        "reason": None if ok else "backup does not match the live ledger",
        "generated_at": _now_iso(),
    }


def _api_events(ctx: ViewContext, params: dict) -> dict:
    store = ctx.store
    entity, err = _resolve_entity(store, _first(params, "entity"))
    if err:
        raise _ApiError("bad_request", err, 400)
    item = _first(params, "item")
    after_seq, err = _int_param(params, "after_seq", 0, 0)
    if err:
        raise _ApiError("bad_request", err, 400)
    limit, err = _int_param(params, "limit", 100, 1, 500)
    if err:
        raise _ApiError("bad_request", err, 400)
    rows = store.list_events(
        entity=entity, item=item, after_seq=after_seq, limit=limit + 1
    )
    truncated = len(rows) > limit
    page = rows[:limit]
    return {
        "events": [_event_public(e) for e in page],
        "next_seq": page[-1]["seq"] if page else after_seq,
        "truncated": truncated,
    }


def _dispatch_api(ctx: ViewContext, raw_path: str, params: dict) -> dict:
    if raw_path == "/api/meta":
        return _api_meta(ctx)
    if raw_path == "/api/items":
        return _api_items(ctx, params)
    if raw_path.startswith("/api/items/"):
        try:
            item_id = unquote(raw_path[len("/api/items/"):], errors="strict")
        except (UnicodeDecodeError, ValueError):
            raise _ApiError("not_found", "item not found", 404)
        if not item_id:
            raise _ApiError("not_found", "item not found", 404)
        return _api_item(ctx, item_id, params)
    if raw_path == "/api/entities":
        return _api_entities(ctx)
    if raw_path == "/api/chain":
        return _api_chain(ctx, params)
    if raw_path == "/api/approvals":
        return _api_approvals(ctx, params)
    if raw_path == "/api/backups":
        return _api_backups(ctx)
    if raw_path == "/api/events":
        return _api_events(ctx, params)
    raise _ApiError("not_found", "not found", 404)


def serve_api(ctx: ViewContext, raw_path: str, query: str) -> tuple[int, bytes, str, str]:
    """Serve one read-only JSON request under ``/api``.

    Implemented from ``docs/local-viewer-api.md`` (the UI contract). Every
    endpoint is SELECT-only: it writes no row, no ``call_log`` row and no audit
    row. Values are JSON-encoded, never interpolated into markup.
    """
    params = parse_qs(query, keep_blank_values=True)
    try:
        payload = _dispatch_api(ctx, raw_path, params)
    except _ApiError as exc:
        return _error(exc.code, exc.message, exc.status)
    except Exception:  # a broken read is a fixed 500, never a traceback
        logging.exception("viewer api failed for %s", raw_path)
        return _error("internal", "internal error", 500)
    return _json_response(payload)


# ------------------------------------------------------------------ dispatch


def serve(ctx: ViewContext, raw_path: str, query: str = "") -> tuple[int, bytes, str, str]:
    """Serve one viewer request (the static bundle, or the JSON API under ``/api``)."""
    if raw_path == API_PREFIX or raw_path.startswith(API_PREFIX + "/"):
        return serve_api(ctx, raw_path, query)
    return serve_bundle(ctx, raw_path)


# --------------------------------------------------------------- client command


def _service_is_up(host: str, port: int, timeout: float = 3.0) -> bool:
    """True when the engine answers on its ``/app`` route (any HTTP status)."""
    try:
        with urlopen(f"http://{host}:{port}/app", timeout=timeout) as response:
            response.read(1)
        return True
    except HTTPError:
        # A 4xx/5xx still means the engine is listening and answering.
        return True
    except (URLError, OSError, ValueError):
        return False


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ledger view",
        description=(
            "Open the read-only ledger viewer that the running engine serves on "
            "its own loopback listener. This command starts nothing: it checks "
            "the service is up, prints the /app/ URL (and optionally opens it), "
            "and exits 2 when the service is not running."
        ),
    )
    parser.add_argument("--config", help="path to a ledger TOML config")
    parser.add_argument(
        "--host", help="engine host (default from the config, usually 127.0.0.1)"
    )
    parser.add_argument(
        "--port", type=int, help="engine port (default from the config, usually 8787)"
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="open the URL with the platform opener",
    )
    args = parser.parse_args(argv)

    config = Config.load(args.config)
    host = args.host or config.server_host
    port = args.port if args.port is not None else config.server_port
    url = f"http://{host}:{port}/app/"

    if not _service_is_up(host, port):
        print(
            f"the ledger service is not running on {host}:{port}; start "
            "promize-ledger.service, then run view again",
            file=sys.stderr,
        )
        return 2
    print(url, flush=True)
    if args.open:
        webbrowser.open(url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
