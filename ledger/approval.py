"""M4: approval tokens — format, issuer and verifier. (Lead-pinned interface.)

The ledger only **verifies and consumes** tokens; it never issues them. For v1
the issuer is a small local CLI run by the approver (`python -m
ledger.approval_cli`), signing with HMAC-SHA256 under a key read from a 0600
file outside the database. Asymmetric signing is deferred, like the anchor
signing, and `alg` travels in the token so it can change later without breaking
old tokens.

Format (pinned, expensive to change)::

    token = base64url_std(canonical_json(payload)) + "." + base64url_std(mac)
    mac   = hmac_sha256(key, canonical_json(payload))
    payload = {v, alg, entity, item, type, action_digest, approver,
               issued_at, expires_at, nonce}

    action_digest = "sha256:" + sha256(canonical_json({type, entity, item, action}))

`action` is the caller's descriptor (amount, recipient, document id, ...).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timedelta
from pathlib import Path

from .canonical import canonical_json
from .errors import ApprovalDenied
from .ids import utcnow_iso

TOKEN_VERSION = 1
TOKEN_ALG = "hmac-sha256"
DEFAULT_TTL_SECONDS = 300


# ---------------------------------------------------------------- encoding


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    padded = text + "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def _add_seconds(iso: str, seconds: float) -> str:
    base = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    moment = base + timedelta(seconds=seconds)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _new_nonce() -> str:
    return secrets.token_urlsafe(24)


# ---------------------------------------------------------------- digest


def action_digest(event_type: str, entity: str, item: str, action: dict | None) -> str:
    material = canonical_json(
        {"type": event_type, "entity": entity, "item": item, "action": action or {}}
    )
    return "sha256:" + hashlib.sha256(material.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- issuing


def issue_token(
    key: bytes,
    *,
    entity: str,
    item: str,
    type: str,  # noqa: A002 - the pinned field name
    approver: str,
    action: dict | None = None,
    ttl_seconds: float = DEFAULT_TTL_SECONDS,
    now: str | None = None,
    issued_at: str | None = None,
    nonce: str | None = None,
) -> dict:
    """Sign a token. Returns ``{"token": ..., "payload": {...}}``."""
    current = now or utcnow_iso()
    issued = issued_at or current
    payload = {
        "v": TOKEN_VERSION,
        "alg": TOKEN_ALG,
        "entity": entity,
        "item": item,
        "type": type,
        "action_digest": action_digest(type, entity, item, action),
        "approver": approver,
        "issued_at": issued,
        "expires_at": _add_seconds(issued, ttl_seconds),
        "nonce": nonce or _new_nonce(),
    }
    body = canonical_json(payload).encode("utf-8")
    mac = hmac.new(key, body, hashlib.sha256).digest()
    return {"token": f"{_b64e(body)}.{_b64e(mac)}", "payload": payload}


# ---------------------------------------------------------------- verifying


def read_payload(token: str) -> dict:
    """Decode the payload without checking the signature (for diagnostics)."""
    try:
        body_b64, _mac_b64 = token.split(".")
        return json.loads(_b64d(body_b64).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ApprovalDenied("malformed approval token") from exc


def verify_token(
    token: str,
    key: bytes,
    *,
    entity: str,
    item: str,
    type: str,  # noqa: A002
    action: dict | None,
    actor: str,
    now: str | None = None,
) -> dict:
    """Verify a token against this exact action. Raises `ApprovalDenied`."""
    if not isinstance(token, str) or token.count(".") != 1:
        raise ApprovalDenied("malformed approval token")
    body_b64, mac_b64 = token.split(".")
    try:
        body = _b64d(body_b64)
        supplied_mac = _b64d(mac_b64)
    except Exception as exc:  # noqa: BLE001
        raise ApprovalDenied("malformed approval token") from exc

    expected_mac = hmac.new(key, body, hashlib.sha256).digest()
    if not hmac.compare_digest(supplied_mac, expected_mac):
        raise ApprovalDenied("approval token signature does not match")

    try:
        payload = json.loads(body.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ApprovalDenied("malformed approval token") from exc
    if not isinstance(payload, dict):
        raise ApprovalDenied("malformed approval token")

    if payload.get("v") != TOKEN_VERSION:
        raise ApprovalDenied("unsupported approval token version")
    if payload.get("alg") != TOKEN_ALG:
        raise ApprovalDenied("unsupported approval token algorithm")
    if (
        payload.get("entity") != entity
        or payload.get("item") != item
        or payload.get("type") != type
    ):
        raise ApprovalDenied("approval token does not match this action")

    expected_digest = action_digest(type, entity, item, action)
    if not hmac.compare_digest(str(payload.get("action_digest", "")), expected_digest):
        raise ApprovalDenied("approval token action digest does not match")

    if payload.get("approver") == actor:
        raise ApprovalDenied("the approver must differ from the actor")

    issued = payload.get("issued_at")
    expires = payload.get("expires_at")
    if not isinstance(issued, str) or not isinstance(expires, str):
        raise ApprovalDenied("approval token has no freshness window")
    current = now or utcnow_iso()
    if issued > current:
        raise ApprovalDenied("approval token is issued in the future")
    if current > expires:
        raise ApprovalDenied("approval token expired")
    if not payload.get("nonce"):
        raise ApprovalDenied("approval token has no nonce")
    return payload


# ---------------------------------------------------------------- key file


def generate_key() -> bytes:
    return os.urandom(32)


def load_key(path: str | Path, *, require_private: bool = True) -> bytes:
    """Read a 0600 key file. Refuses a group- or world-readable key."""
    p = Path(path)
    if not p.exists():
        raise ApprovalDenied(f"approval key file not found: {p}")
    if require_private:
        mode = p.stat().st_mode & 0o777
        if mode & 0o077:
            raise ApprovalDenied(
                f"approval key file {p} must be 0600 (is {oct(mode)})"
            )
    data = p.read_bytes()
    if not data:
        raise ApprovalDenied("approval key file is empty")
    return data


def save_key(path: str | Path, key: bytes, *, force: bool = False) -> None:
    p = Path(path)
    if p.exists() and not force:
        raise ApprovalDenied(f"{p} already exists; pass force to overwrite")
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, key)
    finally:
        os.close(fd)
    os.chmod(p, 0o600)
