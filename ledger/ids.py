"""Sortable ids and UTC timestamps.

Ids are ULID-shaped (48-bit millisecond time + 80-bit randomness, Crockford
base32) with a type prefix, so the first 10 characters decide order and the
rest make collisions negligible. The generator is monotonic within a process so
two ids made in the same millisecond still sort in creation order.
"""

from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timedelta, timezone

_CROCKFORD32 = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

_lock = threading.Lock()
_last_ms = -1
_last_rand = 0


def _encode(value: int, length: int) -> str:
    out = []
    for _ in range(length):
        out.append(_CROCKFORD32[value & 0x1F])
        value >>= 5
    return "".join(reversed(out))


def ulid(now_ms: int | None = None) -> str:
    """Return a 26-character, sortable, monotonic ULID."""
    global _last_ms, _last_rand
    with _lock:
        ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
        if ms <= _last_ms:
            ms = _last_ms
            rand = _last_rand + 1
            if rand >= (1 << 80):
                ms += 1
                rand = int.from_bytes(os.urandom(10), "big")
        else:
            rand = int.from_bytes(os.urandom(10), "big")
        _last_ms = ms
        _last_rand = rand
    return _encode(ms, 10) + _encode(rand, 16)


def new_id(prefix: str) -> str:
    """Return `<prefix>_<ulid>`, e.g. ``evt_01JQ...``."""
    return f"{prefix}_{ulid()}"


def utcnow_iso() -> str:
    """UTC now as ``YYYY-MM-DDTHH:MM:SS.mmmZ`` (server clock, never local)."""
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def utc_after_iso(seconds: float) -> str:
    """UTC now plus ``seconds``, in the same fixed-width format as now.

    Fixed width matters: expiry and grace comparisons are plain string
    comparisons, so no clock parsing is needed on the hot path.
    """
    moment = datetime.now(timezone.utc) + timedelta(seconds=seconds)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")
