"""The engine's built-in read-only viewer (``/app`` on the MCP listener).

The engine already owns its database, so the viewer is GET routes on the same
loopback listener as ``/mcp``: no second process, no second port, no snapshot
and no temp directory. It serves a prebuilt static bundle (``ledger/ui_dist/``)
at the same paths as the hosted cloud app: ``/app`` and its sub-paths, assets
under ``/_next`` and any other top-level asset directory the export ships (for
example ``/brand``), and a read-only JSON API under ``/api``. ``/`` redirects
to ``/app/``.

These tests prove:

* ``/app`` and its sub-paths serve the bundle, with correct content types and
  cache headers, and no directory listing;
* ``/_next`` assets are served and are immutable when hashed;
* a missing bundle answers ``/app`` with a plain, readable page naming the exact
  build command, never a stack trace and never a 500;
* path traversal and symlinks that leave the bundle directory are refused;
* ``/`` redirects to ``/app/``;
* a non-loopback peer gets 403 on pages, assets and API;
* a full pass over the viewer and API writes nothing: row counts, chain heads
  and the ``call_log`` are unchanged, and the backups directory is untouched;
* ``/mcp`` is unchanged (a GET is still 405 with ``Allow: POST``);
* ``view`` starts nothing: it prints the URL when the service is up and exits 2
  when it is not.
"""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import socket
import sqlite3
import stat
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from ledger import __version__, approval, ops, view
from ledger.access import AccessLayer
from ledger.server import McpServer, _is_loopback_peer
from .util import StoreTestCase

SHELL_MARKER = b'<div id="app-shell">promize local viewer</div>'
ASSET_JS = b"console.log('viewer');\n"
ASSET_CSS = b"body{color:#0B0D12}\n"
BRAND_LOCKUP = b'<svg xmlns="http://www.w3.org/2000/svg"><title>lockup</title></svg>\n'
BRAND_SYMBOL = b'<svg xmlns="http://www.w3.org/2000/svg"><title>symbol</title></svg>\n'
HASHED_JS = "main-9f8e7d6c5b4a.js"
KEY = b"view-approval-key-0123456789abcdef"
HOSTILE = "<script>alert('x')</script>"

#: Every viewer route a full read-only pass touches: the bundle, its assets and
#: every read-only API endpoint.
VIEW_ROUTES = (
    "/app",
    "/app/",
    "/app/items",
    "/app/items/",
    "/_next/static/chunks/" + HASHED_JS,
    "/_next/static/css/app.css",
    "/brand/promize-lockup-horizontal.svg",
    "/api/meta",
    "/api/items",
    "/api/entities",
    "/api/chain",
    "/api/approvals",
    "/api/backups",
    "/api/events",
)


def fingerprint(directory: Path) -> dict:
    """Name -> (size, mtime_ns, mode) for every entry, to prove it untouched."""
    out = {}
    for entry in sorted(directory.iterdir()):
        info = entry.stat()
        out[entry.name] = (
            info.st_size,
            info.st_mtime_ns,
            stat.S_IFMT(info.st_mode),
        )
    return out


class ViewerTestCase(StoreTestCase):
    """A store, a synthetic bundle and a running engine on an ephemeral port."""

    def setUp(self) -> None:
        super().setUp()
        self.ui_dist = self.base / "ui_dist"
        (self.ui_dist / "app").mkdir(parents=True)
        (self.ui_dist / "app" / "index.html").write_bytes(
            b"<!doctype html><html><body>" + SHELL_MARKER + b"</body></html>"
        )
        (self.ui_dist / "app" / "items.html").write_bytes(
            b"<!doctype html><html><body><h1>Items</h1></body></html>"
        )
        chunks = self.ui_dist / "_next" / "static" / "chunks"
        chunks.mkdir(parents=True)
        (chunks / HASHED_JS).write_bytes(ASSET_JS)
        css = self.ui_dist / "_next" / "static" / "css"
        css.mkdir(parents=True)
        (css / "app.css").write_bytes(ASSET_CSS)

        # A second top-level asset directory, as the real export ships it: the
        # engine must serve it without knowing the name in advance.
        brand = self.ui_dist / "brand"
        brand.mkdir()
        (brand / "promize-lockup-horizontal.svg").write_bytes(BRAND_LOCKUP)
        (brand / "promize-symbol-ink.svg").write_bytes(BRAND_SYMBOL)

        self.access = AccessLayer(self.store)
        self.server = McpServer(
            self.access, host="127.0.0.1", port=0, ui_dist_dir=self.ui_dist
        )
        self.port = self.server.port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.thread.join(timeout=5)
        super().tearDown()

    # -- helpers ----------------------------------------------------------

    def get(self, path: str) -> tuple[int, bytes, dict]:
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}")
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read(), dict(response.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), dict(exc.headers)

    def get_raw(self, target: str) -> tuple[int, bytes, dict]:
        """Send a raw request target, bypassing urllib's path normalisation."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", target)
            response = conn.getresponse()
            return response.status, response.read(), dict(response.headers)
        finally:
            conn.close()

    def post(self, body: bytes, *, secret: str | None = None, path: str = "/mcp"):
        headers = {"Content-Type": "application/json"}
        if secret:
            headers["Authorization"] = f"Bearer {secret}"
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=body,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode())

    def method(self, verb: str, path: str) -> tuple[int, bytes, dict]:
        """Send an arbitrary HTTP method; return status, body and headers."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(verb, path)
            response = conn.getresponse()
            return response.status, response.read(), dict(response.headers)
        finally:
            conn.close()

    def _table_counts(self) -> dict[str, int]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            return {
                table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                for table in ("events", "items", "entities", "call_log", "approval_nonces")
            }
        finally:
            conn.close()

    def _chain_heads(self) -> dict[str, str]:
        return {entity: self.store.chain_head(entity) for entity in self.store.list_entities()}


class BundleTests(ViewerTestCase):
    def test_app_serves_the_shell(self) -> None:
        status, body, headers = self.get("/app")
        self.assertEqual(status, 200)
        self.assertIn(SHELL_MARKER, body)
        self.assertEqual(headers["Content-Type"], "text/html; charset=utf-8")
        self.assertEqual(headers["Cache-Control"], "no-cache")

    def test_app_with_a_trailing_slash_serves_the_shell(self) -> None:
        status, body, _ = self.get("/app/")
        self.assertEqual(status, 200)
        self.assertIn(SHELL_MARKER, body)

    def test_an_extensionless_app_route_falls_back_to_the_shell(self) -> None:
        status, body, _ = self.get("/app/entities")
        self.assertEqual(status, 200)
        self.assertIn(SHELL_MARKER, body)

    def test_a_built_html_page_is_served_when_present(self) -> None:
        status, body, _ = self.get("/app/items.html")
        self.assertEqual(status, 200)
        self.assertIn(b"<h1>Items</h1>", body)
        self.assertNotIn(SHELL_MARKER, body)

    def test_a_hashed_asset_is_served_immutable(self) -> None:
        status, body, headers = self.get("/_next/static/chunks/" + HASHED_JS)
        self.assertEqual(status, 200)
        self.assertEqual(body, ASSET_JS)
        self.assertEqual(headers["Content-Type"], "text/javascript; charset=utf-8")
        self.assertEqual(headers["Cache-Control"], "public, max-age=31536000, immutable")

    def test_an_unhashed_asset_gets_a_short_cache(self) -> None:
        status, body, headers = self.get("/_next/static/css/app.css")
        self.assertEqual(status, 200)
        self.assertEqual(body, ASSET_CSS)
        self.assertEqual(headers["Content-Type"], "text/css; charset=utf-8")
        self.assertEqual(headers["Cache-Control"], "public, max-age=3600")

    def test_a_missing_asset_is_a_404(self) -> None:
        status, body, _ = self.get("/_next/static/chunks/missing.js")
        self.assertEqual(status, 404)
        self.assertIn(b"<h1>404 Not found</h1>", body)

    def test_a_top_level_brand_asset_is_served(self) -> None:
        status, body, headers = self.get("/brand/promize-lockup-horizontal.svg")
        self.assertEqual(status, 200)
        self.assertEqual(body, BRAND_LOCKUP)
        self.assertEqual(headers["Content-Type"], "image/svg+xml")

    def test_a_second_top_level_brand_asset_is_served(self) -> None:
        status, body, headers = self.get("/brand/promize-symbol-ink.svg")
        self.assertEqual(status, 200)
        self.assertEqual(body, BRAND_SYMBOL)
        self.assertEqual(headers["Content-Type"], "image/svg+xml")

    def test_a_missing_top_level_asset_is_the_404_page(self) -> None:
        status, body, _ = self.get("/brand/promize-nope.svg")
        self.assertEqual(status, 404)
        self.assertIn(b"<h1>404 Not found</h1>", body)

    def test_an_unknown_app_asset_is_a_404(self) -> None:
        status, _, _ = self.get("/app/nope.js")
        self.assertEqual(status, 404)

    def test_a_missing_page_is_a_404(self) -> None:
        status, body, _ = self.get("/_next/")
        self.assertEqual(status, 404)
        self.assertIn(b"<h1>404 Not found</h1>", body)

    def test_no_directory_listing(self) -> None:
        # A directory request never lists its contents; it is the shell (app) or
        # a 404 (assets). The bundle's file names never appear.
        status, body, _ = self.get("/_next/static/chunks/")
        self.assertEqual(status, 404)
        self.assertNotIn(HASHED_JS.encode(), body)

    def test_traversal_is_refused(self) -> None:
        secret = self.base / "secret.txt"
        secret.write_text("do not serve me")
        for target in (
            "/app/%2e%2e/secret.txt",
            "/_next/%2e%2e/%2e%2e/secret.txt",
            "/app/..%2fsecret.txt",
            "/brand/%2e%2e/%2e%2e/secret.txt",
        ):
            with self.subTest(target=target):
                status, body, _ = self.get_raw(target)
                self.assertEqual(status, 404, target)
                self.assertNotIn(b"do not serve me", body)

    def test_a_symlink_out_of_the_bundle_is_refused(self) -> None:
        secret = self.base / "outside.txt"
        secret.write_text("outside the bundle")
        link = self.ui_dist / "app" / "leak.txt"
        try:
            link.symlink_to(secret)
        except OSError:
            self.skipTest("symlinks are not available here")
        status, body, _ = self.get("/app/leak.txt")
        self.assertEqual(status, 404)
        self.assertNotIn(b"outside the bundle", body)

    def test_the_bundle_serves_a_flat_app_html_layout(self) -> None:
        # A Next.js export without trailingSlash puts the shell at app.html.
        flat = self.base / "flat_dist"
        (flat / "_next").mkdir(parents=True)
        (flat / "app.html").write_bytes(b"<html>flat shell</html>")
        server = McpServer(self.access, host="127.0.0.1", port=0, ui_dist_dir=flat)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            request = urllib.request.Request(f"http://127.0.0.1:{server.port}/app")
            with urllib.request.urlopen(request, timeout=10) as response:
                self.assertEqual(response.status, 200)
                self.assertIn(b"flat shell", response.read())
        finally:
            server.shutdown()
            thread.join(timeout=5)


class MissingBundleTests(ViewerTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.missing = self.base / "no_such_bundle"
        self.server = McpServer(
            self.access, host="127.0.0.1", port=0, ui_dist_dir=self.missing
        )
        self.port = self.server.port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def test_app_explains_how_to_build_the_bundle(self) -> None:
        status, body, headers = self.get("/app")
        self.assertEqual(status, 200)
        self.assertIn(b"npm ci", body)
        self.assertIn(b"npm run build:local", body)
        self.assertIn(b"ledger/ui_dist/", body)
        self.assertIn(b"ops/README.md", body)
        # The web app is a separate repository, so the page must not name an
        # engine-side path or a copy step that only exists in that checkout.
        self.assertNotIn(b"cd webapp", body)
        self.assertNotIn(b"copy the built", body)
        self.assertNotIn(b"copy out/", body)
        self.assertNotIn(b"Traceback", body)
        self.assertNotIn(b"500 Internal Server Error", body)
        self.assertEqual(headers["Cache-Control"], "no-store")

    def test_an_app_sub_route_also_explains(self) -> None:
        status, body, _ = self.get("/app/items")
        self.assertEqual(status, 200)
        self.assertIn(b"npm run build:local", body)

    def test_a_missing_asset_is_still_a_404(self) -> None:
        status, _, _ = self.get("/_next/static/chunks/main.js")
        self.assertEqual(status, 404)


class RootRedirectTests(ViewerTestCase):
    def test_root_redirects_to_the_app(self) -> None:
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}/")
        opener = urllib.request.build_opener(urllib.request.HTTPRedirectHandler)
        # Do not follow the redirect; read the 302 itself.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None

        opener = urllib.request.build_opener(NoRedirect)
        try:
            opener.open(request, timeout=5)
            self.fail("the root should redirect")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 302)
            self.assertEqual(exc.headers.get("Location"), "/app/")


class PeerTests(ViewerTestCase):
    def test_loopback_helper(self) -> None:
        self.assertTrue(_is_loopback_peer("127.0.0.1"))
        self.assertTrue(_is_loopback_peer("::1"))
        self.assertTrue(_is_loopback_peer("::ffff:127.0.0.1"))
        self.assertFalse(_is_loopback_peer("10.0.0.1"))
        self.assertFalse(_is_loopback_peer("8.8.8.8"))
        self.assertFalse(_is_loopback_peer(""))
        self.assertFalse(_is_loopback_peer("not-an-address"))

    def test_a_non_loopback_peer_gets_403_on_pages_assets_and_api(self) -> None:
        with mock.patch("ledger.server._is_loopback_peer", return_value=False):
            for path in (
                "/app",
                "/app/items",
                "/_next/static/chunks/" + HASHED_JS,
                "/brand/promize-lockup-horizontal.svg",
                "/api/version",
            ):
                with self.subTest(path=path):
                    status, body, _ = self.get(path)
                    self.assertEqual(status, 403, path)
                    self.assertIn(b"<h1>403 Forbidden</h1>", body)
                    self.assertNotIn(SHELL_MARKER, body)


class ReadOnlyTests(ViewerTestCase):
    def test_a_full_pass_writes_nothing(self) -> None:
        before_counts = self._table_counts()
        before_heads = self._chain_heads()
        for path in VIEW_ROUTES:
            # A 404 for an unimplemented API endpoint is fine; the point is that
            # no request writes.
            self.assertIn(self.get(path)[0], (200, 404), path)
        self.assertEqual(self._table_counts(), before_counts)
        self.assertEqual(self._chain_heads(), before_heads)
        self.assertEqual(before_counts["call_log"], self._table_counts()["call_log"])

    def test_the_backups_directory_is_byte_identical(self) -> None:
        backup_dir = self.base / "backups"
        backup_dir.mkdir(exist_ok=True)
        before = fingerprint(backup_dir)
        for path in VIEW_ROUTES:
            self.get(path)
        self.assertEqual(fingerprint(backup_dir), before)


class McpUnchangedTests(ViewerTestCase):
    def test_get_mcp_is_still_405_with_allow_post(self) -> None:
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}/mcp")
        try:
            urllib.request.urlopen(request, timeout=5)
            self.fail("a GET to /mcp should not succeed")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 405)
            self.assertEqual(exc.headers.get("Allow"), "POST")

    def test_post_mcp_initialize_is_unchanged(self) -> None:
        message = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        status, payload = self.post(json.dumps(message).encode())
        self.assertEqual(status, 200)
        self.assertEqual(payload["result"]["serverInfo"]["name"], "promize-ai-ledger")

    def test_post_to_the_root_is_no_longer_mcp(self) -> None:
        message = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        status, _ = self.post(json.dumps(message).encode(), path="/")
        self.assertEqual(status, 404)

    def test_a_get_outside_the_viewer_is_the_404_page(self) -> None:
        # The static resolver now owns every GET, so an unknown path is the
        # viewer's polite 404 page, not the door's 405.
        status, body, _ = self.get("/nope")
        self.assertEqual(status, 404)
        self.assertIn(b"<h1>404 Not found</h1>", body)

    def test_mcp_keeps_the_base_501_for_put_delete_patch(self) -> None:
        # These answered 501 with no Allow header before the viewer moved onto
        # this listener; the door itself must not have changed.
        for verb in ("PUT", "DELETE", "PATCH"):
            status, _, headers = self.method(verb, "/mcp")
            self.assertEqual(status, 501, verb)
            self.assertIsNone(headers.get("Allow"), verb)
            self.assertNotIn("Cache-Control", headers, verb)

    def test_mcp_keeps_the_base_501_for_head_options_trace(self) -> None:
        for verb in ("HEAD", "OPTIONS", "TRACE"):
            status, _, headers = self.method(verb, "/mcp")
            self.assertEqual(status, 501, verb)
            self.assertIsNone(headers.get("Allow"), verb)


class ApiTestCase(ViewerTestCase):
    """The read-only JSON API contract (``docs/local-viewer-api.md``)."""

    def setUp(self) -> None:
        super().setUp()
        self._seed_api_data()

    def _seed_api_data(self) -> None:
        self.opened = self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.opened",
            data={"label": "Invoice", "title": "Contractor invoice", "owner": self.actor},
        )
        closed = self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.opened",
            data={"label": "Done", "owner": self.actor},
        )
        self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.closed",
            item=closed["item"],
            data={},
            expected_version=self.store.item_version(closed["item"]),
        )
        self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="item.opened",
            data={"label": HOSTILE, "owner": self.actor},
        )
        # One verified, consumed approval: a pending queue row and a history row.
        self.store.approval_key = KEY
        approver = self.store.create_principal("Approver", "agent", actor="admin")
        issued = approval.issue_token(
            KEY,
            entity=self.entity,
            item=self.opened["item"],
            type="payment.authorised",
            approver=approver,
            action={},
        )
        self.store.append_event(
            entity=self.entity,
            actor=self.actor,
            type="payment.authorised",
            item=self.opened["item"],
            data={"action": {}},
            approval_token=issued["token"],
            expected_version=self.store.item_version(self.opened["item"]),
        )

    def api(self, path: str):
        status, body, headers = self.get(path)
        return status, json.loads(body) if body else None, headers


class ApiMetaTests(ApiTestCase):
    def test_meta_shape(self) -> None:
        status, data, headers = self.api("/api/meta")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(data["api_version"], view.API_VERSION)
        self.assertEqual(data["viewer"], "local")
        self.assertTrue(data["read_only"])
        self.assertEqual(data["scope"], "all entities")
        self.assertIn(self.entity, data["entities"])
        self.assertIn(self.entity_b, data["entities"])
        self.assertEqual(data["counts"]["open"], 2)
        self.assertEqual(data["counts"]["closed"], 1)
        self.assertEqual(data["counts"]["total"], 3)
        self.assertEqual(data["counts"]["events"], 5)
        self.assertEqual(data["engine_version"], __version__)
        self.assertEqual(data["database_path"], str(self.db_path))
        self.assertTrue(data["generated_at"].endswith("Z"))


class ApiItemsTests(ApiTestCase):
    def test_default_is_open(self) -> None:
        status, data, _ = self.api("/api/items")
        self.assertEqual(status, 200)
        self.assertEqual(data["status"], "open")
        self.assertEqual(data["limit"], 100)
        self.assertEqual({i["label"] for i in data["items"]}, {"Invoice", HOSTILE})
        self.assertFalse(data["truncated"])
        self.assertIsNone(data["next_cursor"])

    def test_all_includes_closed(self) -> None:
        _, data, _ = self.api("/api/items?status=all")
        self.assertEqual(len(data["items"]), 3)

    def test_a_bad_status_is_400(self) -> None:
        status, data, _ = self.api("/api/items?status=dropped")
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "bad_request")

    def test_limit_bounds_are_400(self) -> None:
        for query in ("limit=0", "limit=501", "limit=zero"):
            with self.subTest(query=query):
                self.assertEqual(self.get(f"/api/items?{query}")[0], 400)

    def test_an_unknown_entity_is_400(self) -> None:
        status, data, _ = self.api("/api/items?entity=nope")
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "bad_request")

    def test_pagination_uses_the_item_id(self) -> None:
        _, first, _ = self.api("/api/items?status=all&limit=2")
        self.assertTrue(first["truncated"])
        self.assertEqual(len(first["items"]), 2)
        self.assertEqual(first["next_cursor"], first["items"][-1]["item"])
        _, second, _ = self.api(
            f"/api/items?status=all&limit=2&after={first['next_cursor']}"
        )
        self.assertFalse(second["truncated"])
        self.assertEqual(len(second["items"]), 1)

    def test_a_hostile_label_is_json_encoded(self) -> None:
        _, data, _ = self.api("/api/items?status=all")
        labels = {i["label"] for i in data["items"]}
        self.assertIn(HOSTILE, labels)


class ApiItemTests(ApiTestCase):
    def test_one_item_with_reduced_events(self) -> None:
        status, data, _ = self.api(f"/api/items/{self.opened['item']}")
        self.assertEqual(status, 200)
        self.assertEqual(data["item"]["item"], self.opened["item"])
        self.assertFalse(data["truncated"])
        self.assertTrue(data["events"])
        for event in data["events"]:
            for dropped in ("prev", "hash", "v", "idem"):
                self.assertNotIn(dropped, event)
            self.assertIn("approval", event)
            self.assertIsInstance(event["data"], dict)

    def test_an_unknown_item_is_404(self) -> None:
        status, data, _ = self.api("/api/items/itm_nope")
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "not_found")

    def test_events_limit_is_validated(self) -> None:
        status, _, _ = self.get(f"/api/items/{self.opened['item']}?events_limit=0")
        self.assertEqual(status, 400)


class ApiEntitiesTests(ApiTestCase):
    def test_counts_and_null_chain_head(self) -> None:
        status, data, _ = self.api("/api/entities")
        self.assertEqual(status, 200)
        by_id = {e["entity"]: e for e in data["entities"]}
        self.assertEqual(by_id[self.entity]["total"], 3)
        self.assertEqual(by_id[self.entity]["open"], 2)
        self.assertIsNotNone(by_id[self.entity]["chain_head"])
        # An entity with no events has an empty head, sent as JSON null.
        self.assertIsNone(by_id[self.entity_b]["chain_head"])
        self.assertEqual(by_id[self.entity_b]["total"], 0)


class ApiChainTests(ApiTestCase):
    def test_chain_verdict(self) -> None:
        status, data, _ = self.api("/api/chain")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertGreater(data["checked"], 0)
        self.assertEqual(data["problems"], [])
        self.assertNotIn("problems_truncated", data)

    def test_an_unknown_entity_is_400(self) -> None:
        self.assertEqual(self.get("/api/chain?entity=nope")[0], 400)


class ApiApprovalsTests(ApiTestCase):
    def test_pending_and_history(self) -> None:
        status, data, _ = self.api("/api/approvals")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["pending"]), 1)
        self.assertEqual(data["pending"][0]["type"], "payment.authorised")
        self.assertNotIn("approval", data["pending"][0])
        self.assertEqual(data["problems"], [])
        self.assertEqual(len(data["history"]), 1)
        self.assertNotIn("token", json.dumps(data))

    def test_an_unknown_entity_is_400(self) -> None:
        self.assertEqual(self.get("/api/approvals?entity=nope")[0], 400)


class ApiEventsTests(ApiTestCase):
    def test_paging_by_seq(self) -> None:
        status, first, _ = self.api("/api/events?limit=2")
        self.assertEqual(status, 200)
        self.assertEqual(len(first["events"]), 2)
        self.assertTrue(first["truncated"])
        self.assertEqual(first["next_seq"], first["events"][-1]["seq"])
        _, second, _ = self.api(f"/api/events?limit=2&after_seq={first['next_seq']}")
        self.assertTrue(second["truncated"])
        _, third, _ = self.api(f"/api/events?limit=2&after_seq={second['next_seq']}")
        self.assertFalse(third["truncated"])
        self.assertEqual(len(third["events"]), 1)

    def test_a_negative_after_seq_is_400(self) -> None:
        self.assertEqual(self.get("/api/events?after_seq=-1")[0], 400)

    def test_an_unknown_item_is_not_an_error(self) -> None:
        status, data, _ = self.api("/api/events?item=itm_nope")
        self.assertEqual(status, 200)
        self.assertEqual(data["events"], [])
        self.assertEqual(data["next_seq"], 0)


class ApiBackupsTests(ApiTestCase):
    def test_no_backup_is_a_clean_empty_result(self) -> None:
        status, data, _ = self.api("/api/backups")
        self.assertEqual(status, 200)
        self.assertFalse(data["ok"])
        self.assertIsNone(data["backup"])
        self.assertEqual(data["reason"], "no backup found")
        self.assertTrue(data["generated_at"].endswith("Z"))
        # The configured backup directory is never disclosed.
        self.assertNotIn(str(self.base / "backups"), json.dumps(data))

    def test_a_backup_is_reported_without_a_filesystem_path(self) -> None:
        backup_dir = self.base / "backups"
        backup_dir.mkdir(exist_ok=True)
        ops.backup_db(self.db_path, backup_dir / ops.backup_name())
        before = fingerprint(backup_dir)
        status, data, _ = self.api("/api/backups")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["backup"])
        self.assertIn("name", data["backup"])
        self.assertIn("at", data["backup"])
        self.assertIn("bytes", data["backup"])
        self.assertNotIn("path", data["backup"])
        self.assertNotIn(str(self.base), json.dumps(data))
        self.assertIsNone(data["reason"])
        self.assertTrue(data["generated_at"].endswith("Z"))
        self.assertTrue(data["chain"]["ok"])
        self.assertIn("problems", data["verified"])
        # Reading the backup leaves the backups directory byte-identical.
        self.assertEqual(fingerprint(backup_dir), before)

    def test_an_unreadable_backup_is_ok_false_not_a_500(self) -> None:
        backup_dir = self.base / "backups"
        backup_dir.mkdir(exist_ok=True)
        (backup_dir / "ledger-garbage.db").write_bytes(b"not a sqlite database")
        status, data, _ = self.api("/api/backups")
        self.assertEqual(status, 200)
        self.assertFalse(data["ok"])
        self.assertEqual(data["reason"], "backup could not be read")
        self.assertNotIn(str(self.base), json.dumps(data))


class ApiErrorTests(ApiTestCase):
    def test_an_unknown_path_is_404(self) -> None:
        status, data, headers = self.api("/api/nope")
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "not_found")
        self.assertEqual(headers["Cache-Control"], "no-store")

    def test_a_post_to_the_api_is_405_allow_get(self) -> None:
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/meta", data=b"{}", method="POST"
        )
        try:
            urllib.request.urlopen(request, timeout=5)
            self.fail("a POST to /api should not succeed")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 405)
            self.assertEqual(exc.headers.get("Allow"), "GET")

    def test_another_method_on_the_api_is_405_allow_get(self) -> None:
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/meta", data=b"{}", method="PUT"
        )
        try:
            urllib.request.urlopen(request, timeout=5)
            self.fail("a PUT to /api should not succeed")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 405)
            self.assertEqual(exc.headers.get("Allow"), "GET")

    def test_every_viewer_route_refuses_other_methods_with_405_allow_get(self) -> None:
        # The contract: GET only, any other method is 405 with `Allow: GET`,
        # including HEAD, OPTIONS and TRACE (they used to be a bare 501).
        for verb in ("POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "TRACE"):
            for path in ("/api/meta", "/app/", "/_next/static/chunks/x.js"):
                status, _, headers = self.method(verb, path)
                self.assertEqual(status, 405, f"{verb} {path}")
                self.assertEqual(headers.get("Allow"), "GET", f"{verb} {path}")
                self.assertEqual(
                    headers.get("Cache-Control"), "no-store", f"{verb} {path}"
                )

    def test_a_405_on_the_api_carries_no_store(self) -> None:
        for verb in ("POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "TRACE"):
            _, _, headers = self.method(verb, "/api/meta")
            self.assertEqual(headers.get("Cache-Control"), "no-store", verb)

    def test_the_api_never_writes(self) -> None:
        before = self._table_counts()
        before_heads = self._chain_heads()
        for path in (
            "/api/meta",
            "/api/items?status=all",
            f"/api/items/{self.opened['item']}",
            "/api/entities",
            "/api/chain",
            "/api/approvals",
            "/api/events",
        ):
            self.assertEqual(self.get(path)[0], 200, path)
        self.assertEqual(self._table_counts(), before)
        self.assertEqual(self._chain_heads(), before_heads)


class ResolverTests(unittest.TestCase):
    def test_safe_segments_rejects_escapes(self) -> None:
        self.assertIsNone(view._safe_segments(".."))
        self.assertIsNone(view._safe_segments("a/../../b"))
        self.assertIsNone(view._safe_segments("a\\b"))
        self.assertIsNone(view._safe_segments("a\x00b"))
        self.assertEqual(view._safe_segments("/app/items/"), ["app", "items"])

    def test_cache_control(self) -> None:
        self.assertEqual(view._cache_control("index.html"), "no-cache")
        self.assertEqual(
            view._cache_control("main-9f8e7d6c5b4a.js"),
            "public, max-age=31536000, immutable",
        )
        self.assertEqual(view._cache_control("app.css"), "public, max-age=3600")


class ViewCommandTests(ViewerTestCase):
    def test_view_prints_the_url_when_the_service_is_up(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = view.main(["--host", "127.0.0.1", "--port", str(self.port)])
        self.assertEqual(rc, 0)
        self.assertIn(f"http://127.0.0.1:{self.port}/app/", out.getvalue())

    def test_view_opens_the_url_when_asked(self) -> None:
        with mock.patch("ledger.view.webbrowser.open") as opener:
            with contextlib.redirect_stdout(io.StringIO()):
                rc = view.main(["--host", "127.0.0.1", "--port", str(self.port), "--open"])
        self.assertEqual(rc, 0)
        opener.assert_called_once_with(f"http://127.0.0.1:{self.port}/app/")

    def test_view_exits_2_when_the_service_is_not_running(self) -> None:
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        unused = probe.getsockname()[1]
        probe.close()
        with contextlib.redirect_stderr(io.StringIO()):
            rc = view.main(["--host", "127.0.0.1", "--port", str(unused)])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
