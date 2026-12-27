"""M7 trial report: the week's measurement, read-only, as Markdown.

The metrics are the trial-report contract, and nothing here invents a new one:

1. reads before writes per ``routine_run``, plus per-principal-per-day reads and
   writes as the robust fallback (``routine_run`` is caller-supplied);
2. stale-write refusals by reason, and every refusal by reason;
3. items per ``(entity, status)`` and transitions per day;
4. recorded ``item.opened`` events per principal per entity, with an optional
   shadow-list column so a made-promise count can be compared;
5. each entity's chain verification result;
6. the M8 addition: whether the shared rules (``entity all``) were read before a
   write, and shared reads per principal per day.

It is a **read-only** report: the connection is opened with SQLite's
``mode=ro``, the store class is never used, no migration runs, no writer lock is
taken and neither the database nor its sidecars are written. It produces text
for a human, so it deliberately names principals and reasons; it never returns a
secret (a secret is not in the database to begin with).
"""

from __future__ import annotations

from pathlib import Path

from .config import Config
from .db import connect as _connect
from .ids import utcnow_iso
from .ops import chain_report

# The vocabulary the access layer actually writes (see ledger/access.py and
# ledger/stats.py). Kept local so a change there cannot silently reclassify a
# metric here. A content read that satisfies the write receipt counts here too,
# so the metric matches the gate it measures: `list_items` is logged by
# `access.list_items_page` and now authorises a write.
READ_TOOLS = ("list_open", "list_items", "get")
WRITE_TOOLS = ("open", "transition", "close", "batch_verify")
STALE_REASONS = ("StaleWrite", "StaleHead")

_TITLE = "# promize.ai fleet trial report"


def _read_tools_sql() -> str:
    return ", ".join(f"'{tool}'" for tool in READ_TOOLS)


def _write_tools_sql() -> str:
    return ", ".join(f"'{tool}'" for tool in WRITE_TOOLS)


def _rows(conn, sql: str, params: tuple = ()) -> list[dict]:
    return [dict(row) for row in conn.execute(sql, params)]


def reads_before_writes(conn, *, shared: str = "all") -> dict:
    """Per (principal, routine_run): was a successful read at or before the first write?

    ``rowid`` breaks a same-millisecond tie in insertion order, so a read that
    landed first in the log counts as first even when the timestamps are equal.

    M8: each run also reports whether a successful **shared** read (``entity =
    all``, the fleet rules) came before the first write. A run can be read-first
    on both, on one, or on neither; the two are reported separately so the
    shared obligation (read before acting) is measurable on its own. Only ledger
    calls are observable: a chat reply, a message or a decision that never opens
    an item is not counted, and the ledger cannot prove the model applied what it
    read.
    """
    rows = _rows(
        conn,
        "SELECT COALESCE(p.name, c.principal) AS principal, c.routine_run, "
        " MIN(CASE WHEN c.outcome = 'ok' AND c.tool IN "
        f"({_read_tools_sql()}) THEN c.rowid END) AS read_rowid, "
        " MIN(CASE WHEN c.outcome = 'ok' AND c.tool IN "
        f"({_write_tools_sql()}) THEN c.rowid END) AS write_rowid, "
        " MIN(CASE WHEN c.outcome = 'ok' AND c.entity = ? AND c.tool IN "
        f"({_read_tools_sql()}) THEN c.rowid END) AS shared_read_rowid "
        "FROM call_log c LEFT JOIN principals p ON p.principal = c.principal "
        "WHERE c.principal IS NOT NULL AND c.routine_run IS NOT NULL "
        "AND c.routine_run <> '' "
        "GROUP BY 1, 2 ORDER BY 1, 2",
        (shared,),
    )
    runs = []
    for row in rows:
        write_rowid = row["write_rowid"]
        if write_rowid is None:
            runs.append({**row, "read_first": None, "shared_first": None})
            continue
        read_rowid = row["read_rowid"]
        shared_rowid = row["shared_read_rowid"]
        runs.append(
            {
                **row,
                "read_first": read_rowid is not None and read_rowid < write_rowid,
                "shared_first": shared_rowid is not None and shared_rowid < write_rowid,
            }
        )
    with_writes = [r for r in runs if r["read_first"] is not None]
    return {
        "runs": runs,
        "runs_with_writes": len(with_writes),
        "runs_with_read_first": sum(1 for r in with_writes if r["read_first"]),
        "runs_with_shared_read_first": sum(
            1 for r in with_writes if r["shared_first"]
        ),
        "runs_without_routine_id": len(
            _rows(
                conn,
                "SELECT 1 FROM call_log WHERE principal IS NOT NULL "
                "AND (routine_run IS NULL OR routine_run = '') LIMIT 1",
            )
        )
        > 0,
    }


def per_principal_day(conn) -> list[dict]:
    """The robust fallback: reads, writes and refusals per principal per day."""
    return _rows(
        conn,
        "SELECT COALESCE(p.name, c.principal) AS principal, "
        " substr(c.at, 1, 10) AS day, "
        " SUM(CASE WHEN c.outcome = 'ok' AND c.tool IN "
        f"({_read_tools_sql()}) THEN 1 ELSE 0 END) AS reads, "
        " SUM(CASE WHEN c.outcome = 'ok' AND c.tool IN "
        f"({_write_tools_sql()}) THEN 1 ELSE 0 END) AS writes, "
        " SUM(CASE WHEN c.outcome <> 'ok' THEN 1 ELSE 0 END) AS refused "
        "FROM call_log c LEFT JOIN principals p ON p.principal = c.principal "
        "WHERE c.principal IS NOT NULL "
        "GROUP BY 1, 2 ORDER BY 2, 1",
    )


def shared_reads_per_day(conn, *, shared: str = "all") -> list[dict]:
    """M8: successful shared-scope reads per principal per day."""
    return _rows(
        conn,
        "SELECT COALESCE(p.name, c.principal) AS principal, "
        " substr(c.at, 1, 10) AS day, COUNT(*) AS shared_reads "
        "FROM call_log c LEFT JOIN principals p ON p.principal = c.principal "
        "WHERE c.outcome = 'ok' AND c.entity = ? "
        f"AND c.tool IN ({_read_tools_sql()}) "
        "GROUP BY 1, 2 ORDER BY 2, 1",
        (shared,),
    )


def refusals_by_reason(conn) -> list[dict]:
    return _rows(
        conn,
        "SELECT COALESCE(reason, '(none)') AS reason, COUNT(*) AS n "
        "FROM call_log WHERE outcome <> 'ok' "
        "GROUP BY reason ORDER BY n DESC, reason",
    )


def stale_refusals(conn) -> list[dict]:
    like = " OR ".join(f"c.reason LIKE '{prefix}%'" for prefix in STALE_REASONS)
    return _rows(
        conn,
        "SELECT COALESCE(p.name, c.principal) AS principal, "
        "COALESCE(e.name, c.entity) AS entity, "
        "COALESCE(c.reason, '(none)') AS reason, COUNT(*) AS n "
        "FROM call_log c "
        "LEFT JOIN principals p ON p.principal = c.principal "
        "LEFT JOIN entities e ON e.entity = c.entity "
        f"WHERE c.outcome <> 'ok' AND ({like}) "
        "GROUP BY 1, 2, 3 ORDER BY 4 DESC, 1, 2",
    )


def items_per_state(conn) -> list[dict]:
    return _rows(
        conn,
        "SELECT COALESCE(e.name, i.entity) AS entity, i.status, COUNT(*) AS n "
        "FROM items i LEFT JOIN entities e ON e.entity = i.entity "
        # ordinals: the alias `entity` collides with i.entity in GROUP BY
        "GROUP BY 1, 2 ORDER BY 1, 2",
    )


def transitions_per_day(conn) -> list[dict]:
    return _rows(
        conn,
        "SELECT substr(v.at, 1, 10) AS day, COALESCE(e.name, v.entity) AS entity, "
        " SUM(CASE WHEN v.type = 'item.opened' THEN 1 ELSE 0 END) AS opened, "
        " SUM(CASE WHEN v.type = 'item.opened' THEN 0 ELSE 1 END) AS transitions "
        "FROM events v LEFT JOIN entities e ON e.entity = v.entity "
        "GROUP BY 1, 2 ORDER BY 1, 2",
    )


def recorded_promises(conn) -> list[dict]:
    """``item.opened`` events per principal per entity: what the ledger recorded."""
    return _rows(
        conn,
        "SELECT COALESCE(e.name, v.entity) AS entity, "
        "COALESCE(p.name, v.actor) AS principal, COUNT(*) AS recorded "
        "FROM events v LEFT JOIN entities e ON e.entity = v.entity "
        "LEFT JOIN principals p ON p.principal = v.actor "
        "WHERE v.type = 'item.opened' "
        "GROUP BY 1, 2 ORDER BY 1, 3 DESC, 2",
    )


# ----------------------------------------------------------------- markdown


def _table(headers: list[str], rows: list[list]) -> str:
    if not rows:
        return "_(none)_"
    lines = ["| " + " | ".join(headers) + " |"]
    lines.append("|" + "|".join("---" for _ in headers) + "|")
    for row in rows:
        lines.append("| " + " | ".join("" if v is None else str(v) for v in row) + " |")
    return "\n".join(lines)


def _percent(part: int, total: int) -> str:
    if not total:
        return "n/a"
    return f"{part}/{total} ({round(100 * part / total)}%)"


def render(
    db_path,
    metrics: dict,
    chain: dict,
    *,
    shadow=None,
    entity_names=None,
    generated_at=None,
) -> str:
    shadow = shadow or {}
    entity_names = entity_names or {}
    generated_at = generated_at or utcnow_iso()
    reads = metrics["reads_before_writes"]
    out = [
        _TITLE,
        "",
        f"Generated: {generated_at}",
        "",
        f"Source: `{db_path}`, opened read-only (`mode=ro`): no store, no",
        "migration, no writer lock, and nothing in the database or its sidecars",
        "was written.",
        "",
        "## 1. Reads before writes (per routine run)",
        "",
        "A run with at least one successful write counts as read-first when that",
        "principal logged a successful `list_open`, `list_items` or `get` at or",
        "before the first write in the log. `routine_run` is caller-supplied, so the",
        "per-principal figure below is the robust fallback.",
        "",
        f"- Runs with writes: **{reads['runs_with_writes']}**",
        f"- Read before the first write: **{_percent(reads['runs_with_read_first'], reads['runs_with_writes'])}**",
    ]
    if reads["runs_without_routine_id"]:
        out.append(
            "- Some calls carried no `routine_run`; they cannot be grouped this way,"
            " which is why the per-day figure is reported too."
        )
    out += [
        "",
        _table(
            [
                "principal",
                "routine_run",
                "own-entity read first",
                "shared read (all) first",
            ],
            [
                [
                    r["principal"],
                    r["routine_run"],
                    "no write"
                    if r["read_first"] is None
                    else ("yes" if r["read_first"] else "no"),
                    "no write"
                    if r["shared_first"] is None
                    else ("yes" if r["shared_first"] else "no"),
                ]
                for r in reads["runs"]
                if r["read_first"] is not None
            ],
        ),
        "",
        "### Per principal per day (fallback)",
        "",
        "Every successful read and write of that day, shared ones included; the",
        "shared reads are broken out separately below.",
        "",
        _table(
            ["principal", "day", "reads", "writes", "refused"],
            [
                [r["principal"], r["day"], r["reads"], r["writes"], r["refused"]]
                for r in metrics["per_principal_day"]
            ],
        ),
        "",
        "### Shared rules read before a write (M8, entity `all`)",
        "",
        "The M8 obligation: before acting, read the fleet rules in the shared",
        "entity. Only ledger calls are observable, and a receipt proves a read",
        "call happened, not that it was applied; a chat reply, message or email",
        "is not counted.",
        "",
        f"- Runs with writes: **{reads['runs_with_writes']}**",
        f"- Shared rules read before the first write: **{_percent(reads['runs_with_shared_read_first'], reads['runs_with_writes'])}**",
        "",
        "### Shared reads per principal per day",
        "",
        _table(
            ["principal", "day", "shared reads"],
            [
                [r["principal"], r["day"], r["shared_reads"]]
                for r in metrics["shared_reads_per_day"]
            ],
        ),
        "",
        "## 2. Refusals",
        "",
        "### Stale-write refusals (per principal and entity)",
        "",
        _table(
            ["principal", "entity", "reason", "count"],
            [
                [r["principal"], r["entity"], r["reason"], r["n"]]
                for r in metrics["stale_refusals"]
            ],
        ),
        "",
        "### Every refusal by reason",
        "",
        _table(
            ["reason", "count"],
            [[r["reason"], r["n"]] for r in metrics["refusals_by_reason"]],
        ),
        "",
        "## 3. Items and transitions",
        "",
        "### Items per state",
        "",
        _table(
            ["entity", "status", "items"],
            [[r["entity"], r["status"], r["n"]] for r in metrics["items_per_state"]],
        ),
        "",
        "### Transitions per day",
        "",
        _table(
            ["day", "entity", "opened", "transitions"],
            [
                [r["day"], r["entity"], r["opened"], r["transitions"]]
                for r in metrics["transitions_per_day"]
            ],
        ),
        "",
        "## 4. Recorded promises (item.opened per principal per entity)",
        "",
        "Recorded is what the ledger holds. Made is the shadow list, when one was",
        "supplied; an agent with no shadow entry is recorded-only.",
        "",
        _table(
            ["entity", "principal", "recorded", "made (shadow)", "match"],
            [
                [
                    r["entity"],
                    r["principal"],
                    r["recorded"],
                    shadow.get(r["principal"], "-"),
                    (
                        "-"
                        if r["principal"] not in shadow
                        else (
                            "yes"
                            if int(shadow[r["principal"]]) == r["recorded"]
                            else "no"
                        )
                    ),
                ]
                for r in metrics["recorded_promises"]
            ],
        ),
        "",
        "## 5. Chain verification per entity",
        "",
        _table(
            ["entity", "events", "head", "chain"],
            [
                [
                    entity_names.get(entity, entity),
                    chain["counts"].get(entity, 0),
                    (chain["heads"].get(entity) or "")[:16] + "…"
                    if chain["heads"].get(entity)
                    else "(empty)",
                    "ok" if entity not in chain["by_entity"] else "BROKEN",
                ]
                for entity in chain["entities"]
            ],
        ),
        "",
    ]
    if chain["ok"]:
        out.append(f"Every entity's chain verifies ({chain['checked']} events checked).")
    else:
        out.append("**Chain verification FAILED:**")
        out.append("")
        out.extend(f"- {problem}" for problem in chain["problems"])
    out.append("")
    return "\n".join(out)


def build(db_path, *, config: Config | None = None, shadow=None) -> dict:
    """Compute the report without writing the database."""
    db_path = Path(db_path)
    if not db_path.exists():
        return {"ok": False, "error": f"database does not exist: {db_path}"}
    config = config or Config(
        db_path=db_path,
        migrations_dir=db_path.parent / "migrations",
        anchor_dir=db_path.parent / "anchors",
    )
    try:
        conn = _connect(db_path, config, read_only=True)
    except Exception as exc:  # noqa: BLE001 - a report failure is a typed result
        return {"ok": False, "error": f"cannot open the ledger read-only: {exc}"}
    try:
        entity_names = {
            row["entity"]: row["name"]
            for row in conn.execute("SELECT entity, name FROM entities")
        }
        shared = str(config.shared_scope_name)
        metrics = {
            "reads_before_writes": reads_before_writes(conn, shared=shared),
            "shared_reads_per_day": shared_reads_per_day(conn, shared=shared),
            "per_principal_day": per_principal_day(conn),
            "refusals_by_reason": refusals_by_reason(conn),
            "stale_refusals": stale_refusals(conn),
            "items_per_state": items_per_state(conn),
            "transitions_per_day": transitions_per_day(conn),
            "recorded_promises": recorded_promises(conn),
        }
        chain = chain_report(conn)
    except Exception as exc:  # noqa: BLE001 - sqlite errors are typed results here
        return {"ok": False, "error": f"cannot read the ledger: {exc}"}
    finally:
        conn.close()
    markdown = render(
        db_path, metrics, chain, shadow=shadow, entity_names=entity_names
    )
    return {
        "ok": True,
        "db": str(db_path),
        "markdown": markdown,
        "chain": {
            "ok": chain["ok"],
            "checked": chain["checked"],
            "entities": chain["entities"],
            "problems": chain["problems"],
        },
    }


def write(db_path, dest, *, config: Config | None = None, shadow=None) -> dict:
    """Build the report and write it to ``dest`` (parents are created)."""
    result = build(db_path, config=config, shadow=shadow)
    if not result["ok"]:
        return result
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(result["markdown"], encoding="utf-8")
    return {
        "ok": True,
        "path": str(dest),
        "bytes": dest.stat().st_size,
        "chain_ok": result["chain"]["ok"],
        "db": result["db"],
    }


__all__ = ["build", "write", "render", "reads_before_writes"]
