"""Signed, query-bound cursors for paged reads (M3 F9).

A cursor is base64url of a small JSON body plus an HMAC-SHA256 over that body
with a per-process key, so it cannot be forged. The body also carries the query
it was issued for, so a cursor from one query cannot be replayed against
another. Decode failures raise `InvalidEvent`, which the door maps to a tool
error and the access layer logs as a refusal.

The signing key is per-process: a server restart invalidates outstanding
cursors, which is fine for a local paging cursor. It is never the event or
approval key.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

from .canonical import canonical_json
from .errors import InvalidEvent


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    if not isinstance(text, str):
        raise InvalidEvent("bad cursor")
    padded = text + "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except Exception as exc:  # noqa: BLE001 - any decode failure is a bad cursor
        raise InvalidEvent("bad cursor") from exc


def encode(payload: dict, key: bytes, *, query: str) -> str:
    body = canonical_json({"p": payload, "q": query}).encode("utf-8")
    mac = hmac.new(key, body, hashlib.sha256).digest()
    return f"{_b64e(body)}.{_b64e(mac)}"


def decode(token: str | None, key: bytes, *, query: str) -> dict:
    if token is None or token == "":
        return {}
    parts = token.split(".")
    if len(parts) != 2:
        raise InvalidEvent("bad cursor")
    body = _b64d(parts[0])
    supplied_mac = _b64d(parts[1])
    expected_mac = hmac.new(key, body, hashlib.sha256).digest()
    if not hmac.compare_digest(supplied_mac, expected_mac):
        raise InvalidEvent("bad cursor signature")
    try:
        wrapper = json.loads(body.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise InvalidEvent("bad cursor") from exc
    if (
        not isinstance(wrapper, dict)
        or wrapper.get("q") != query
        or not isinstance(wrapper.get("p"), dict)
    ):
        raise InvalidEvent("cursor does not match this query")
    return wrapper["p"]
