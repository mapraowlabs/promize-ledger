"""Canonical form and the event seal.

Canonical JSON v1 (a documented, deterministic subset of RFC 8785):

* objects serialised with sorted keys and compact separators ``("," ":"")``;
* UTF-8, ``ensure_ascii=False``;
* values limited to ``null``, ``true``/``false``, strings, integers, arrays and
  objects. Floats are refused, because two honest machines must not compute
  two different hashes for the same number.

The hash covers every event field except ``hash`` itself, including ``prev`` and
``approval``, plus a pinned algorithm name and hash version inside the preimage.
That makes the algorithm part of the seal, so a later change can be verified
rather than guessed.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

from .errors import NonCanonicalValue

HASH_ALG = "sha256"
HASH_VERSION = 1

# Fields of an event that are sealed. ``hash`` is intentionally absent.
SEALED_FIELDS = (
    "id",
    "seq",
    "at",
    "v",
    "entity",
    "item",
    "actor",
    "type",
    "data",
    "prev",
    "approval",
)


def _check_scalars(value: Any) -> None:
    # F11: every refusal is a typed NonCanonicalValue, so no bare ValueError can
    # escape to the door as an "internal error". It subclasses ValueError, so M1
    # callers that caught ValueError are unaffected.
    if isinstance(value, float):
        raise NonCanonicalValue("floats are not allowed in canonical JSON v1")
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise NonCanonicalValue("object keys must be strings")
            _check_scalars(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_scalars(item)
    elif value is None or isinstance(value, (str, int, bool)):
        return
    elif isinstance(value, (bytes, bytearray)):
        raise NonCanonicalValue("bytes must be encoded before sealing")
    else:
        raise NonCanonicalValue(f"unsupported value type: {type(value).__name__}")


def canonical_json(value: Any) -> str:
    """Return the canonical JSON text for ``value``."""
    _check_scalars(value)
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except ValueError as exc:  # defensive: keep the refusal typed
        raise NonCanonicalValue(str(exc)) from exc


def sealed_payload(event: dict) -> dict:
    """The exact preimage that the hash is computed over."""
    payload = {"alg": HASH_ALG, "hv": HASH_VERSION}
    for field in SEALED_FIELDS:
        payload[field] = event.get(field)
    return payload


def event_hash(event: dict) -> str:
    """Return ``<alg>:<hex>`` for an event mapping."""
    digest = hashlib.sha256(canonical_json(sealed_payload(event)).encode("utf-8"))
    return f"{HASH_ALG}:{digest.hexdigest()}"


def hash_ok(event: dict) -> bool:
    """Constant-time check that a stored event still matches its seal."""
    stored = event.get("hash") or ""
    return hmac.compare_digest(stored, event_hash(event))
