"""Rules: the closed event-type list, payload validation, and the projection
fold.

Only a ``type`` from the closed list can move an item, so a caller may write
anything it likes in ``data`` and still cannot invent a state. Item ids are
never read out of ``data``: batch membership lives in ``event_items``.

Deferred to later milestones (kept out of the list on purpose, so an unknown
type is refused rather than half-applied):

* ``item.superseded`` — the review left its fold semantics open; not in M1.
* approval-gated types (``payment.*``, ``signature.*``, ``message.*``) — they
  arrive with the signed token in M4.
"""

from __future__ import annotations

import hashlib
from typing import Any

from .canonical import canonical_json
from .errors import InvalidEvent, UnknownEventType

# Event types that move one item.
SINGLE_TYPES = (
    "item.opened",
    "item.owner_set",
    "item.blocked",
    "item.unblocked",
    "item.closed",
    "item.dropped",
)

# Event types that move many items in one all-or-nothing transaction.
BATCH_TYPES = ("item.verified",)

# M4 gated types: a pair per action, `authorised` before it runs and
# `executed`/`failed` after. `authorised` needs a signed approval token;
# anything outside this closed set (including `payment.cancelled`) is refused.
GATED_KINDS = ("payment", "signature", "message")
GATED_SUFFIXES = ("authorised", "executed", "failed")
GATED_TYPES = frozenset(
    f"{kind}.{suffix}" for kind in GATED_KINDS for suffix in GATED_SUFFIXES
)

EVENT_TYPES = frozenset(SINGLE_TYPES + BATCH_TYPES + tuple(GATED_TYPES))

# Statuses that no transition may silently overwrite.
TERMINAL = ("dropped",)


def is_gated(event_type: str) -> bool:
    return event_type in GATED_TYPES


def is_known(event_type: str) -> bool:
    return event_type in EVENT_TYPES


def require_known(event_type: str) -> None:
    if event_type not in EVENT_TYPES:
        raise UnknownEventType(event_type)


def validate_data(event_type: str, data: Any) -> None:
    """Check the shape of ``data`` for a known type. Extra fields are allowed."""
    if not isinstance(data, dict):
        raise InvalidEvent("data must be an object")
    # entity and actor are resolved from the key and sealed at the top level of
    # the event. A body copy inside `data` is inert but confusing, so refuse it.
    for reserved in ("entity", "actor"):
        if reserved in data:
            raise InvalidEvent(f"{reserved} belongs to the key, not to data")

    if event_type in GATED_TYPES:
        if event_type.endswith(".authorised"):
            if not isinstance(data.get("action"), dict):
                raise InvalidEvent("a gated authorised event needs an action object")
            if data.get("external_ref") is not None and not isinstance(
                data["external_ref"], str
            ):
                raise InvalidEvent("external_ref must be a string")
        else:
            if not isinstance(data.get("authorised_event_id"), str) or not data[
                "authorised_event_id"
            ]:
                raise InvalidEvent("a gated outcome event needs authorised_event_id")
            if not isinstance(data.get("external_ref"), str) or not data[
                "external_ref"
            ]:
                raise InvalidEvent("a gated outcome event needs external_ref")
        return

    if event_type == "item.opened":
        for key in ("label", "owner"):
            value = data.get(key)
            if not isinstance(value, str) or not value.strip():
                raise InvalidEvent(f"item.opened requires a non-empty {key}")
        for key in ("title", "due", "kind", "source"):
            if data.get(key) is not None and not isinstance(data[key], str):
                raise InvalidEvent(f"item.opened {key} must be a string")

    elif event_type == "item.owner_set":
        owner = data.get("owner")
        if not isinstance(owner, str) or not owner.strip():
            raise InvalidEvent("item.owner_set requires a non-empty owner")
        if data.get("from") is not None and not isinstance(data["from"], str):
            raise InvalidEvent("item.owner_set from must be a string")

    elif event_type in ("item.blocked", "item.unblocked", "item.closed", "item.dropped"):
        if data.get("reason") is not None and not isinstance(data["reason"], str):
            raise InvalidEvent(f"{event_type} reason must be a string")

    elif event_type == "item.verified":
        if "items" in data:
            raise InvalidEvent("batch item ids belong in the relation, not in data")
        if "count" in data and (
            isinstance(data["count"], bool) or not isinstance(data["count"], int)
        ):
            raise InvalidEvent("item.verified count must be an integer")
        if data.get("reason") is not None and not isinstance(data["reason"], str):
            raise InvalidEvent("item.verified reason must be a string")
        if data.get("at") is not None and not isinstance(data["at"], str):
            raise InvalidEvent("item.verified at must be a string")


def validate_transition(event_type: str, current: dict, data: dict) -> None:
    """Reject a legal-shape write that makes no sense against the projection."""
    status = current["status"]

    if event_type == "item.owner_set":
        if status != "open":
            raise InvalidEvent(f"owner can only be set on an open item, not {status}")
        if not current.get("owner"):
            # An item always has an owner from open, so this is defensive only.
            return
        if data["owner"] == current["owner"]:
            raise InvalidEvent("item.owner_set is a no-op: owner unchanged")

    elif event_type == "item.blocked":
        if status == "blocked":
            raise InvalidEvent("item is already blocked")
        if status in ("closed", *TERMINAL):
            raise InvalidEvent(f"cannot block a {status} item")

    elif event_type == "item.unblocked":
        if status != "blocked":
            raise InvalidEvent("item is not blocked")

    elif event_type == "item.closed":
        if status in TERMINAL:
            raise InvalidEvent(f"cannot close a {status} item")

    elif event_type == "item.dropped":
        if status == "dropped":
            raise InvalidEvent("item is already dropped")


def reduce_entity(
    entity: str,
    events: list[dict],
    batch_items: dict[str, list[dict]],
) -> dict[str, dict]:
    """Pure fold of one entity's events into its item projection.

    Deterministic: replaying the same events yields byte-for-byte the same
    rows. ``batch_items`` maps event id -> [{'item_id', 'expected_version'}].
    """
    items: dict[str, dict] = {}
    for ev in events:
        etype = ev["type"]
        data = ev["data"]
        item_id = ev["item"]

        if etype == "item.opened":
            items[item_id] = {
                "item": item_id,
                "entity": entity,
                "status": "open",
                "label": data.get("label"),
                "title": data.get("title"),
                "owner": data.get("owner"),
                "due": data.get("due"),
                "kind": data.get("kind"),
                "source": data.get("source"),
                "created_seq": ev["seq"],
                "last_seq": ev["seq"],
                "last_hash": ev["hash"],
                "rev": 1,
                "superseded_by": None,
            }
            continue

        if etype == "item.verified":
            for rel in batch_items.get(ev["id"], []):
                target = items.get(rel["item_id"])
                if target is None:
                    raise InvalidEvent(
                        f"verified event {ev['id']} names unknown item {rel['item_id']}"
                    )
                target["last_seq"] = ev["seq"]
                target["last_hash"] = ev["hash"]
                target["rev"] += 1
            continue

        target = items.get(item_id)
        if target is None:
            raise InvalidEvent(f"event {ev['id']} names unknown item {item_id}")

        if etype == "item.owner_set":
            target["owner"] = data["owner"]
        elif etype == "item.blocked":
            target["status"] = "blocked"
        elif etype == "item.unblocked":
            target["status"] = "open"
        elif etype == "item.closed":
            target["status"] = "closed"
        elif etype == "item.dropped":
            target["status"] = "dropped"
        elif is_gated(etype):
            pass  # a gated event is a fact on the item; it changes no status
        else:  # pragma: no cover - require_known guards this earlier
            raise UnknownEventType(etype)

        target["last_seq"] = ev["seq"]
        target["last_hash"] = ev["hash"]
        target["rev"] += 1

    return items


def version_token(item: dict) -> str:
    """Opaque stale-write token for an item, derived from its chain state.

    A caller cannot guess it from the item id or a small revision number: it is
    a hash over the item, its entity, its event count and the hash of the last
    event on it. It changes on every event and rebuilds identically from the
    log, so a read-issued token survives a projection rebuild.
    """
    material = canonical_json(
        {
            "entity": item["entity"],
            "item": item["item"],
            "rev": item["rev"],
            "last_hash": item["last_hash"],
        }
    )
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
    return f"ver_{digest}"
