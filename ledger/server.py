"""M3: the localhost HTTP MCP surface.

One process, one SQLite file, a JSON-RPC 2.0 endpoint at ``/mcp`` over loopback
only. The transport is HTTP, never stdio, so exactly one process owns the
database (plan, decision 1).

The door is thin: it translates MCP tool calls into M2 access calls and
resolves the key from the request header. It never trusts ``entity`` or
``actor`` from the arguments, never returns a stack trace, and logs refusals it
can attribute (access refusals and auth failures are already logged by M2).
"""

from __future__ import annotations

import ipaddress
import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__, view
from .access import COORDINATOR, AccessLayer
from .errors import InvalidEvent, LedgerError
from .rules import GATED_TYPES

PROTOCOL_VERSION = "2025-06-18"
SERVER_NAME = "promize-ai-ledger"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

_PURPOSE = {
    "type": "string",
    "description": "Stated purpose of the call; recorded in the call log.",
}
_ROUTINE = {
    "type": "string",
    "description": "Routine-run id; makes a skipped read visible afterwards.",
}
_CURSOR = {
    "type": "string",
    "description": "Opaque cursor from a previous page. Do not build one.",
}
_LIMIT = {"type": "integer", "minimum": 1, "description": "Page size, capped by the server."}
# M8: the neutral shared scope. The advertised enum is the configured
# `[shared_scope] name` (see `tool_defs_for`), so a renamed scope is advertised
# correctly; the access layer, not this schema, is the authority on which value
# is accepted, and any other value is refused through the typed-refusal path,
# never a traceback. The default is "all".
SHARED_SCOPE_DEFAULT = "all"
_SCOPE = {
    "type": "string",
    "enum": [SHARED_SCOPE_DEFAULT],
    "description": (
        "Shared scope: the configured shared scope name (default 'all') reads "
        "(or, for a writer whose entity name is listed in "
        "[shared_scope] write_entities, writes) the cross-entity shared rules "
        "instead of your own entity."
    ),
}

TOOL_DEFS = [
    {
        "name": "open",
        "description": "Open a new commitment item in the key's entity.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "label": {"type": "string"},
                "title": {"type": "string"},
                "owner": {"type": "string"},
                "due": {"type": "string"},
                "kind": {"type": "string"},
                "source": {"type": "string"},
                "idem": {"type": "string"},
                "purpose": _PURPOSE,
                "scope": _SCOPE,
                "routine_run": _ROUTINE,
            },
            "required": ["label", "owner"],
            "additionalProperties": False,
        },
    },
    {
        "name": "transition",
        "description": (
            "Change an item: item.owner_set, item.blocked, item.unblocked or "
            "item.dropped. A gated "
            "payment/signature/message action also goes here: *."
            "authorised needs approval_token, then *.executed/*.failed needs "
            "authorised_event_id and external_ref."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "item": {"type": "string"},
                "type": {"type": "string"},
                "data": {"type": "object"},
                "owner": {"type": "string"},
                "reason": {"type": "string"},
                "expected_version": {"type": "string"},
                "approval_token": {"type": "string"},
                "action": {"type": "object"},
                "authorised_event_id": {"type": "string"},
                "external_ref": {"type": "string"},
                "purpose": _PURPOSE,
                "scope": _SCOPE,
                "routine_run": _ROUTINE,
            },
            "required": ["item", "type", "expected_version"],
            "additionalProperties": False,
        },
    },
    {
        "name": "close",
        "description": "Close an item; closing twice returns the original close event.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "item": {"type": "string"},
                "expected_version": {"type": "string"},
                "reason": {"type": "string"},
                "scope": _SCOPE,
                "purpose": _PURPOSE,
                "routine_run": _ROUTINE,
            },
            "required": ["item", "expected_version"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_open",
        "description": "List open items. The coordinator sees a non-sensitive view across entities.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cursor": _CURSOR,
                "limit": _LIMIT,
                "scope": _SCOPE,
                "purpose": _PURPOSE,
                "routine_run": _ROUTINE,
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get",
        "description": "Get one item and a cursor-paged slice of its history.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "item": {"type": "string"},
                "cursor": _CURSOR,
                "limit": _LIMIT,
                "purpose": _PURPOSE,
                "routine_run": _ROUTINE,
                "scope": _SCOPE,
            },
            "required": ["item"],
            "additionalProperties": False,
        },
    },
    {
        "name": "batch_verify",
        "description": "Confirm many items in one event; all-or-nothing.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "item": {"type": "string"},
                            "expected_version": {"type": "string"},
                        },
                        "required": ["item", "expected_version"],
                    },
                },
                "reason": {"type": "string"},
                "at": {"type": "string"},
                "purpose": _PURPOSE,
                "scope": _SCOPE,
                "routine_run": _ROUTINE,
            },
            "required": ["items"],
            "additionalProperties": False,
        },
    },
    {
        "name": "verify_chain",
        "description": "Verify the per-entity hash chain. The coordinator may name an entity.",
        "inputSchema": {
            "type": "object",
            "properties": {"entity": {"type": "string"}, "purpose": _PURPOSE, "routine_run": _ROUTINE},
            "additionalProperties": False,
        },
    },
    {
        "name": "whoami",
        "description": "Report the principal, entity and role resolved from your key.",
        "inputSchema": {
            "type": "object",
            "properties": {"purpose": _PURPOSE, "routine_run": _ROUTINE},
            "additionalProperties": False,
        },
    },
    {
        "name": "stats",
        "description": (
            "Coordinator-only aggregate call counts (reads, writes, refusals) "
            "per hour or day. Counts only, never callers, purposes or items."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "since": {
                    "type": "string",
                    "description": "ISO-8601 window start; default now minus 24 hours.",
                },
                "bucket": {
                    "type": "string",
                    "enum": ["hour", "day"],
                    "description": "Bucket size; default hour.",
                },
                "purpose": _PURPOSE,
                "routine_run": _ROUTINE,
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list_items",
        "description": (
            "List items with a status filter (open, closed or all; default "
            "open). The coordinator sees a non-sensitive view across entities."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["open", "closed", "all"],
                    "description": "Status filter; default open.",
                },
                "cursor": _CURSOR,
                "limit": _LIMIT,
                "scope": _SCOPE,
                "purpose": _PURPOSE,
                "routine_run": _ROUTINE,
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list_entities",
        "description": (
            "List entities with their item counts (open, closed, total). A "
            "reader sees its own entity; the coordinator sees the roll-up."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": _SCOPE,
                "purpose": _PURPOSE,
                "routine_run": _ROUTINE,
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "backup_status",
        "description": (
            "Coordinator-only: the latest backup file's time and size, and the "
            "verified chain head the ops backup code records."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"purpose": _PURPOSE, "routine_run": _ROUTINE},
            "additionalProperties": False,
        },
    },
    {
        "name": "approvals",
        "description": (
            "Read-only approvals: the queue of authorised actions without an "
            "outcome, plus the consumed-approval history. No approval token is "
            "read or used."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": _LIMIT,
                "scope": _SCOPE,
                "purpose": _PURPOSE,
                "routine_run": _ROUTINE,
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "trial_report",
        "description": (
            "Coordinator-only: the M7 fleet trial report (read-only; never "
            "written)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"purpose": _PURPOSE, "routine_run": _ROUTINE},
            "additionalProperties": False,
        },
    },
    {
        "name": "rename_entity",
        "description": (
            "Admin-only: rename a live entity's display name. Metadata only: "
            "no key is minted, no item is written and the chain is untouched. "
            "The principal must hold the admin capability."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "entity": {
                    "type": "string",
                    "description": "entity id or its current display name",
                },
                "name": {"type": "string", "description": "new display name"},
                "purpose": _PURPOSE,
                "routine_run": _ROUTINE,
            },
            "required": ["entity", "name"],
            "additionalProperties": False,
        },
    },
]

TOOL_NAMES = frozenset(tool["name"] for tool in TOOL_DEFS)


def tool_defs_for(shared_scope_name: str | None = None) -> list[dict]:
    """The tool schemas with the configured shared scope name in the enum.

    The door advertises `scope` with the name the access layer actually accepts
    (verification F-M8-4), so `[shared_scope] name` is the single source of
    truth. A copy is returned; `TOOL_DEFS` stays the shipped default.
    """
    name = str(shared_scope_name or SHARED_SCOPE_DEFAULT)
    defs = json.loads(json.dumps(TOOL_DEFS))
    for tool in defs:
        scope = tool.get("inputSchema", {}).get("properties", {}).get("scope")
        if isinstance(scope, dict) and isinstance(scope.get("enum"), list):
            scope["enum"] = [name]
    return defs

# F10: the door enforces the declared inputSchema by rejecting unknown
# arguments, so a misspelled or injected extra fails closed.
ALLOWED_ARGS = {
    tool["name"]: frozenset(tool["inputSchema"].get("properties", {}))
    for tool in TOOL_DEFS
}

# The body may claim identity, but the key always wins; these two are accepted
# and dropped rather than refused, so a client that sends them is not broken.
# Every other unknown argument fails closed.
IGNORED_ARGS = frozenset({"entity", "actor"})


class McpApplication:
    """Transport-independent MCP request handling, for tests and the server."""

    def __init__(self, access: AccessLayer, *, server_name: str = SERVER_NAME) -> None:
        self.access = access
        self.server_name = server_name
        self.tool_defs = tool_defs_for(
            getattr(access.store.config, "shared_scope_name", SHARED_SCOPE_DEFAULT)
        )

    def handle(self, message, headers):
        if isinstance(message, list):
            if not message:
                return self._error(None, INVALID_REQUEST, "empty batch")
            responses = [
                response
                for response in (self._handle_one(item, headers) for item in message)
                if response is not None
            ]
            return responses or None
        return self._handle_one(message, headers)

    def _handle_one(self, message, headers):
        if not isinstance(message, dict):
            return self._error(None, INVALID_REQUEST, "request must be an object")
        request_id = message.get("id")
        notification = "id" not in message
        if message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            if notification:
                return None
            return self._error(request_id, INVALID_REQUEST, "invalid JSON-RPC request")

        method = message["method"]
        params = message.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            if notification:
                return None
            return self._error(request_id, INVALID_PARAMS, "params must be an object")

        try:
            if method == "initialize":
                return None if notification else self._ok(request_id, self._initialize())
            if method in ("notifications/initialized", "initialized"):
                return None
            if method == "ping":
                return None if notification else self._ok(request_id, {})
            if method == "tools/list":
                return (
                    None
                    if notification
                    else self._ok(request_id, {"tools": self.tool_defs})
                )
            if method == "resources/list":
                return None if notification else self._ok(request_id, {"resources": []})
            if method == "prompts/list":
                return None if notification else self._ok(request_id, {"prompts": []})
            if method == "tools/call":
                return None if notification else self._tools_call(request_id, params, headers)
            if notification:
                return None
            return self._error(request_id, METHOD_NOT_FOUND, f"method not found: {method}")
        except Exception:  # noqa: BLE001 - never leak a traceback over the wire
            logging.exception("mcp handler failed for method %s", method)
            if notification:
                return None
            return self._error(request_id, INTERNAL_ERROR, "internal error")

    def _initialize(self):
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": self.server_name, "version": __version__},
        }

    def _tools_call(self, request_id, params, headers):
        name = params.get("name")
        args = params.get("arguments")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return self._error(request_id, INVALID_PARAMS, "arguments must be an object")
        if name not in TOOL_NAMES:
            return self._error(request_id, INVALID_PARAMS, f"unknown tool: {name}")

        secret = self._secret(headers)
        if not secret:
            self.access.record_refusal(
                tool=name,
                reason="missing key",
                purpose=args.get("purpose"),
                routine_run=args.get("routine_run"),
            )
            return self._ok(
                request_id,
                self._tool_error("missing key: send Authorization: Bearer <secret>"),
            )

        ctx = None
        try:
            ctx = self.access.authenticate(
                secret, purpose=args.get("purpose"), routine_run=args.get("routine_run")
            )
            unknown = sorted(set(args) - ALLOWED_ARGS[name] - IGNORED_ARGS)
            if unknown:
                raise InvalidEvent(f"unknown argument(s): {', '.join(unknown)}")
            result = self._dispatch(name, ctx, args)
        except LedgerError as exc:
            # F8: door-level refusals (missing argument, bad cursor, unknown
            # argument) are logged here; access already logged and flagged the
            # ones it produced, so nothing is logged twice.
            if not getattr(exc, "logged_by_access", False):
                self.access.record_refusal(
                    tool=name,
                    reason=f"{type(exc).__name__}: {exc}",
                    caller=ctx.key_id if ctx else None,
                    principal=ctx.principal if ctx else None,
                    entity=ctx.entity if ctx else None,
                    purpose=args.get("purpose"),
                    routine_run=args.get("routine_run"),
                )
            return self._ok(request_id, self._tool_error(f"{type(exc).__name__}: {exc}"))
        except Exception:  # noqa: BLE001 - never leak a traceback over the wire
            logging.exception("tool %s failed", name)
            return self._ok(request_id, self._tool_error("internal error"))
        return self._ok(request_id, self._tool_ok(result))

    def _dispatch(self, name, ctx, args):
        if name == "whoami":
            return self.access.whoami(ctx)

        if name == "open":
            data = {
                key: args[key]
                for key in ("label", "title", "owner", "due", "kind")
                if args.get(key) is not None
            }
            event = self.access.open_item(
                ctx,
                data,
                source=args.get("source"),
                idem=args.get("idem"),
                purpose=args.get("purpose"),
                routine_run=args.get("routine_run"),
                scope=args.get("scope"),
            )
            return self._event_summary(event)

        if name == "transition":
            item = self._require(args, "item")
            type_ = self._require(args, "type")  # noqa: A001
            version = self._require(args, "expected_version")
            if type_ in GATED_TYPES:
                return self._dispatch_gated(ctx, args, item, type_, version)
            raw_data = args.get("data")
            if raw_data is None:
                raw_data = {}
            if not isinstance(raw_data, dict):
                # Keep this a typed error so the wire stays clean and the
                # server logs no traceback.
                raise InvalidEvent("data must be an object")
            data = dict(raw_data)
            for key in ("owner", "reason"):
                if args.get(key) is not None and key not in data:
                    data[key] = args[key]
            event = self.access.transition(
                ctx,
                item,
                type_,
                data,
                version,
                purpose=args.get("purpose"),
                routine_run=args.get("routine_run"),
                scope=args.get("scope"),
            )
            return self._event_summary(event)

        if name == "close":
            item = self._require(args, "item")
            version = self._require(args, "expected_version")
            event = self.access.close(
                ctx,
                item,
                version,
                reason=args.get("reason"),
                purpose=args.get("purpose"),
                routine_run=args.get("routine_run"),
                scope=args.get("scope"),
            )
            return self._event_summary(event)

        if name == "list_open":
            return self.access.list_open_page(
                ctx,
                cursor=args.get("cursor"),
                limit=args.get("limit"),
                purpose=args.get("purpose"),
                routine_run=args.get("routine_run"),
                scope=args.get("scope"),
            )

        if name == "get":
            return self.access.get_page(
                ctx,
                self._require(args, "item"),
                cursor=args.get("cursor"),
                limit=args.get("limit"),
                purpose=args.get("purpose"),
                routine_run=args.get("routine_run"),
                scope=args.get("scope"),
            )

        if name == "batch_verify":
            items = self._require(args, "items")
            if not isinstance(items, list):
                raise InvalidEvent("items must be an array")
            event = self.access.batch_verify(
                ctx,
                items,
                reason=args.get("reason"),
                at=args.get("at"),
                purpose=args.get("purpose"),
                routine_run=args.get("routine_run"),
                scope=args.get("scope"),
            )
            return self._event_summary(event)

        if name == "verify_chain":
            return self.access.verify_chain(
                ctx,
                entity=args.get("entity"),
                purpose=args.get("purpose"),
                routine_run=args.get("routine_run"),
            )

        if name == "stats":
            return self.access.stats(
                ctx,
                since=args.get("since"),
                bucket=args.get("bucket", "hour"),
                purpose=args.get("purpose"),
                routine_run=args.get("routine_run"),
            )

        if name == "list_items":
            return self.access.list_items_page(
                ctx,
                status=args.get("status"),
                cursor=args.get("cursor"),
                limit=args.get("limit"),
                purpose=args.get("purpose"),
                routine_run=args.get("routine_run"),
                scope=args.get("scope"),
            )

        if name == "list_entities":
            return self.access.list_entities(
                ctx,
                purpose=args.get("purpose"),
                routine_run=args.get("routine_run"),
                scope=args.get("scope"),
            )

        if name == "backup_status":
            return self.access.backup_status(
                ctx,
                purpose=args.get("purpose"),
                routine_run=args.get("routine_run"),
            )

        if name == "approvals":
            return self.access.approvals(
                ctx,
                limit=args.get("limit"),
                purpose=args.get("purpose"),
                routine_run=args.get("routine_run"),
                scope=args.get("scope"),
            )

        if name == "trial_report":
            return self.access.trial_report(
                ctx,
                purpose=args.get("purpose"),
                routine_run=args.get("routine_run"),
            )

        if name == "rename_entity":
            return self.access.rename_entity(
                ctx,
                self._require(args, "entity"),
                self._require(args, "name"),
                purpose=args.get("purpose"),
                routine_run=args.get("routine_run"),
            )

        raise InvalidEvent(f"unknown tool {name}")  # pragma: no cover - guarded above

    def _dispatch_gated(self, ctx, args, item, type_, version):
        data = args.get("data")
        data = data if isinstance(data, dict) else {}
        purpose = args.get("purpose")
        routine_run = args.get("routine_run")
        if type_.endswith(".authorised"):
            action = args.get("action")
            if action is None:
                action = data.get("action")
            if not isinstance(action, dict):
                raise InvalidEvent("a gated authorised event needs an action object")
            external_ref = args.get("external_ref")
            if external_ref is None:
                external_ref = data.get("external_ref")
            event = self.access.record_authorised(
                ctx,
                item,
                type_,
                action,
                self._require(args, "approval_token"),
                version,
                external_ref=external_ref,
                purpose=purpose,
                routine_run=routine_run,
                scope=args.get("scope"),
            )
        else:
            authorised_id = args.get("authorised_event_id")
            if authorised_id is None:
                authorised_id = data.get("authorised_event_id")
            if not authorised_id:
                raise InvalidEvent("authorised_event_id is required")
            external_ref = args.get("external_ref")
            if external_ref is None:
                external_ref = data.get("external_ref")
            if not external_ref:
                raise InvalidEvent("external_ref is required")
            event = self.access.record_outcome(
                ctx,
                item,
                type_,
                authorised_id,
                external_ref,
                version,
                purpose=purpose,
                routine_run=routine_run,
                scope=args.get("scope"),
            )
        return self._event_summary(event)

    def _event_summary(self, event):
        summary = {
            "event_id": event["id"],
            "seq": event["seq"],
            "type": event["type"],
            "item": event["item"],
        }
        # A write that created nothing (a reused `source`, a repeated `idem`,
        # an idempotent close) says so, instead of looking like a fresh create.
        if event.get("deduped"):
            summary["deduped"] = True
        if event["item"]:
            item = self.access.store.get_item(event["item"])
            summary["status"] = item["status"] if item else None
            summary["version_token"] = item["version_token"] if item else None
        else:
            summary["count"] = event["data"].get("count")
        return summary

    @staticmethod
    def _require(args, key):
        value = args.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            raise InvalidEvent(f"{key} is required")
        return value

    @staticmethod
    def _secret(headers):
        header = headers.get("Authorization") or ""
        if header.lower().startswith("bearer "):
            token = header[7:].strip()
            if token:
                return token
        value = headers.get("X-Ledger-Key")
        if value:
            return value.strip()
        return None

    @staticmethod
    def _ok(request_id, result):
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    @staticmethod
    def _error(request_id, code, message):
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": code, "message": message},
        }

    @staticmethod
    def _tool_ok(result):
        return {
            "content": [{"type": "text", "text": json.dumps(result, default=str)}],
            "structuredContent": result,
            "isError": False,
        }

    @staticmethod
    def _tool_error(message):
        return {"content": [{"type": "text", "text": message}], "isError": True}


def _is_loopback_peer(address) -> bool:
    """True only for a loopback peer (``127.0.0.1`` or ``::1``).

    The viewer never trusts a header for this; it reads the socket peer. An
    IPv4-mapped ``::ffff:127.0.0.1`` is accepted because the kernel presents it
    that way on a dual-stack listener. Everything else, including a missing or
    unparsable address, fails closed.
    """
    if not address:
        return False
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if ip.is_loopback:
        return True
    mapped = getattr(ip, "ipv4_mapped", None)
    return bool(mapped is not None and mapped.is_loopback)


def _is_viewer_path(path: str) -> bool:
    """True for the viewer's GET routes: the app, its assets and the API."""
    return (
        path == view.APP_PREFIX
        or path.startswith(view.APP_PREFIX + "/")
        or path.startswith(view.NEXT_PREFIX + "/")
        or path == view.API_PREFIX
        or path.startswith(view.API_PREFIX + "/")
    )


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # noqa: A003 - silence the default stderr log
        return

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path != "/mcp":
            if _is_viewer_path(path):
                # The viewer is GET-only; a POST gets the contract's 405.
                self._method_not_allowed()
            else:
                self._send(404, b'{"error":"not found"}')
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length else b""
        try:
            message = json.loads(raw.decode("utf-8")) if raw else None
        except Exception:  # noqa: BLE001 - malformed body is a parse error
            self._send_json(
                400,
                {"jsonrpc": "2.0", "id": None, "error": {"code": PARSE_ERROR, "message": "parse error"}},
            )
            return
        if message is None:
            self._send_json(
                400,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": INVALID_REQUEST, "message": "empty request"},
                },
            )
            return
        response = self.server.app.handle(message, self.headers)
        if response is None:
            self._send(202, b"")
        else:
            self._send_json(200, response)

    def _method_not_allowed(self):
        # The viewer routes are GET only: any other method on them gets the
        # contract's 405 with `Allow: GET`, and the response stays cache-free
        # because it may sit in front of live ledger data. Everywhere else
        # (`/mcp` and unknown paths) answers exactly as the door did before the
        # viewer moved onto this listener: the base handler's 501.
        path = self.path.split("?", 1)[0]
        if _is_viewer_path(path):
            self._send(405, b"", extra={"Allow": "GET", "Cache-Control": "no-store"})
        else:
            self.send_error(501, "Unsupported method (%r)" % self.command)

    do_PUT = _method_not_allowed
    do_DELETE = _method_not_allowed
    do_PATCH = _method_not_allowed
    do_HEAD = _method_not_allowed
    do_OPTIONS = _method_not_allowed
    do_TRACE = _method_not_allowed

    def do_GET(self):
        # The read-only viewer shares this listener with /mcp. `/` sends the
        # browser to the app and /mcp itself stays POST-only: a GET there is
        # still a 405 with Allow: POST. Every other GET is a static-bundle
        # request: the resolver serves a file when one is under the bundle and
        # the polite 404 page when none is, so a new top-level asset directory
        # needs no engine change. `/api` is dispatched to its own handlers by
        # `view.serve`, and `/mcp` is excluded here, so neither the API contract
        # nor the door changes.
        raw_path = self.path.split("?", 1)[0]
        if raw_path == "/":
            self._redirect("/app/")
            return
        if raw_path == "/mcp":
            self._send(405, b"", extra={"Allow": "POST"})
            return
        self._serve_viewer()

    def _serve_viewer(self):
        # Reachable from loopback only, checked on every request. No key, no
        # login, no session. A non-loopback peer gets 403 and no page. This
        # covers the static bundle, its assets and the read-only JSON API alike.
        if not _is_loopback_peer(self.client_address[0]):
            self._send_ui(403, view._forbidden_page(), "text/html; charset=utf-8", "no-store")
            return
        ctx = self.server.view_context
        raw_path = self.path.split("?", 1)[0]
        query = self.path.split("?", 1)[1] if "?" in self.path else ""
        try:
            status, body, content_type, cache_control = view.serve(ctx, raw_path, query)
        except Exception:  # a broken read must not kill the listener
            logging.exception("viewer request failed for %s", raw_path)
            status = 500
            body = view.server_error_page()
            content_type, cache_control = "text/html; charset=utf-8", "no-store"
        self._send_ui(status, body, content_type, cache_control)

    def _redirect(self, location):
        """A small, cache-free redirect for `/` -> `/app/`."""
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _send_json(self, code, payload):
        self._send(code, json.dumps(payload, default=str).encode("utf-8"))

    def _send(self, code, body, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("MCP-Protocol-Version", PROTOCOL_VERSION)
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send_ui(self, code, body, content_type, cache_control):
        """A viewer response (bundle asset or plain page); no MCP headers."""
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if body:
            self.wfile.write(body)


class McpServer:
    """Owns the HTTP listener. Start it in a thread for tests, or run it."""

    def __init__(
        self,
        access: AccessLayer,
        host: str = "127.0.0.1",
        port: int = 8787,
        *,
        server_name: str = SERVER_NAME,
        ui_dist_dir: str | Path | None = None,
    ) -> None:
        self.app = McpApplication(access, server_name=server_name)
        self._httpd = ThreadingHTTPServer((host, port), _Handler)
        self._httpd.daemon_threads = True
        self._httpd.app = self.app
        # The built-in viewer is a prebuilt static bundle served read-only from
        # the engine's own listener; there is no second process, port or
        # snapshot. `ui_dist_dir` overrides where the bundle is installed.
        self._httpd.view_context = view.ViewContext(
            config=access.store.config,
            store=access.store,
            bind_host=host,
            bind_port=self.port,
            **({"ui_dist_dir": Path(ui_dist_dir)} if ui_dist_dir is not None else {}),
        )

    @property
    def host(self) -> str:
        return self._httpd.server_address[0]

    @property
    def port(self) -> int:
        return self._httpd.server_address[1]

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/mcp"

    def serve_forever(self) -> None:
        self._httpd.serve_forever()

    def shutdown(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


__all__ = [
    "McpApplication",
    "McpServer",
    "TOOL_DEFS",
    "tool_defs_for",
    "PROTOCOL_VERSION",
]
