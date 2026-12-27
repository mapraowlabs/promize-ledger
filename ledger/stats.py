"""Read-only aggregate view over the append-only ``call_log`` (M6 ``stats``).

Aggregate counts only. One ``GROUP BY`` query folds bucket, tool and
success/refusal into the response, so the cost is one indexed range scan plus a
bounded number of groups, never a per-row pass per bucket. Nothing here touches
the event store, the item projection or the hash chain, and nothing here returns
a call id, a caller, a principal, an entity, a purpose, a reason, an item id or
a label: a coordinator gets counts, and only counts.

The window is clamped to ``MAX_BUCKETS`` buckets, so a very old ``since`` cannot
return an unbounded number of rows. The returned ``since`` is the window that
was actually used. Buckets are sparse: a bucket with no calls is not listed.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .errors import InvalidEvent

# Classification is by the tool names the access layer writes to call_log. The
# ledger's own `stats` call is a read and is counted, but the current call is
# logged after the aggregate, so it is not inside its own response.
#
# The phase-2 read batch (`list_items`, `list_entities`, `approvals`) and the two
# coordinator reads (`backup_status`, `trial_report`) are reads too. They were
# added after this set was written, so without them a daily reads card shows
# their calls under `other` instead of counting them (Alpha Writer's reads-card
# feedback). All five return counts or content and never write.
READ_TOOLS = frozenset(
    {
        "list_open",
        "list_items",
        "list_entities",
        "get",
        "approvals",
        "whoami",
        "verify_chain",
        "backup_status",
        "trial_report",
        "stats",
    }
)
WRITE_TOOLS = frozenset({"open", "transition", "close", "batch_verify"})
# Only these names may appear as keys in `totals.by_tool`. `authenticate` is the
# one internal name the access layer writes; every other name is folded into
# `other`, so the field can never echo an arbitrary string a caller gets logged.
KNOWN_TOOLS = READ_TOOLS | WRITE_TOOLS | frozenset({"authenticate"})
OTHER_TOOL = "other"

BUCKETS = ("hour", "day")
_BUCKET_FORMAT = {"hour": "%Y-%m-%dT%H:00:00Z", "day": "%Y-%m-%dT00:00:00Z"}
_BUCKET_SECONDS = {"hour": 3600, "day": 86400}
DEFAULT_BUCKET = "hour"
DEFAULT_WINDOW = timedelta(hours=24)
# 31 days hourly, or about two years daily. A `since` older than this is moved
# forward to the oldest bucket in the window.
MAX_BUCKETS = 744


def _parse_instant(value, *, field) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise InvalidEvent(f"{field} must be an ISO-8601 timestamp")
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise InvalidEvent(f"{field} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso_millis(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def _bucket_start(moment: datetime, bucket: str) -> datetime:
    if bucket == "day":
        return moment.replace(hour=0, minute=0, second=0, microsecond=0)
    return moment.replace(minute=0, second=0, microsecond=0)


def compute(conn, *, since=None, bucket=DEFAULT_BUCKET, now=None, max_buckets=MAX_BUCKETS) -> dict:
    """Aggregate the call log for ``[since, now]``.

    ``conn`` is a connection whose rows are ``sqlite3.Row``. ``now`` defaults to
    the server clock and exists for deterministic tests.
    """
    if bucket not in BUCKETS:
        raise InvalidEvent(f"bucket must be one of: {', '.join(BUCKETS)}")
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)

    since_dt = now - DEFAULT_WINDOW if since is None else _parse_instant(since, field="since")

    step = _BUCKET_SECONDS[bucket]
    oldest = _bucket_start(now, bucket) - timedelta(seconds=step * (max_buckets - 1))
    if since_dt < oldest:
        since_dt = oldest
    since_iso = _iso_millis(since_dt)

    fmt = _BUCKET_FORMAT[bucket]
    rows = conn.execute(
        f"SELECT strftime('{fmt}', at) AS bucket, tool, "
        "CASE WHEN outcome = 'ok' THEN 'ok' ELSE 'refused' END AS outcome_class, "
        "COUNT(*) AS n FROM call_log WHERE at >= ? "
        "GROUP BY bucket, tool, outcome_class ORDER BY bucket",
        (since_iso,),
    ).fetchall()

    buckets: dict[str, dict] = {}
    by_tool: dict[str, int] = {}
    totals = {"calls": 0, "reads": 0, "writes": 0, "refused": 0, "by_tool": by_tool}
    for row in rows:
        at = row["bucket"]
        count = int(row["n"])
        slot = buckets.setdefault(at, {"at": at, "reads": 0, "writes": 0, "refused": 0})
        name = row["tool"] if row["tool"] in KNOWN_TOOLS else OTHER_TOOL
        by_tool[name] = by_tool.get(name, 0) + count
        totals["calls"] += count
        if row["outcome_class"] == "refused":
            slot["refused"] += count
            totals["refused"] += count
        elif row["tool"] in WRITE_TOOLS:
            slot["writes"] += count
            totals["writes"] += count
        elif row["tool"] in READ_TOOLS:
            slot["reads"] += count
            totals["reads"] += count

    return {
        "since": since_iso,
        "bucket": bucket,
        "buckets": [buckets[key] for key in sorted(buckets)],
        "totals": totals,
    }


__all__ = [
    "compute",
    "READ_TOOLS",
    "WRITE_TOOLS",
    "KNOWN_TOOLS",
    "BUCKETS",
    "MAX_BUCKETS",
    "DEFAULT_BUCKET",
]
