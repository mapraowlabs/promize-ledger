"""M8 fleet-rules seed: the recovery copy of the shared entity, re-applied after a wipe.

A design decision: a wipe keeps wiping the whole database, including `all`, and
the fleet rules survive because they are also kept in a versioned file. An
operator re-applies that file after it creates `all`, so the same run that
leaves a clean ledger also restores the rules without anyone re-authoring them
by hand.

The file is tab-separated, one rule per line:

    SOURCE<TAB>LABEL<TAB>OWNER<TAB>TITLE<TAB>DUE

`SOURCE` is the stable idempotency key: ``open`` is unique on
``(entity, source)``, so re-applying a row returns the original open and never
creates a second event. `TITLE` and `DUE` may be empty. Lines starting with `#`
are comments. A malformed row is a hard error, so a typo fails the deploy
closed instead of silently seeding a half set.

Honest limits, deliberately kept here:

* The seed is a **recovery copy, not the source of truth**. The live ledger is
  authoritative; this file exists so a wipe loses no rule.
* It writes **off the door**, straight into the store, as the fixed actor
  ``promize-seed``. The M8 shared read receipt therefore does not apply: this is
  an operator action, not a decision agent acting on what it read. The event
  chain still audits every seeded rule under ``promize-seed``.
* It carries no filter for entity neutrality. `all` must hold no Alpha or
  Beta names, people or amounts; that is a rule checked by inspection, not
  something the ledger can enforce.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .errors import InvalidEvent

# The fixed actor a seeded event is chained under. It is not a principal row:
# `events.actor` is a seam for exactly this kind of operator attribution.
SEED_ACTOR = "promize-seed"

COLUMNS = ("source", "label", "owner", "title", "due")
REQUIRED_COLUMNS = ("source", "label", "owner")


@dataclass(frozen=True)
class SeedRow:
    source: str
    label: str
    owner: str
    title: str = ""
    due: str = ""

    def data(self) -> dict:
        """The `item.opened` data for this rule (empty fields are omitted)."""
        payload = {"label": self.label, "owner": self.owner}
        if self.title:
            payload["title"] = self.title
        if self.due:
            payload["due"] = self.due
        return payload


def parse(text: str, *, path: str = "<seed>") -> list[SeedRow]:
    """Parse the seed file text. Any malformed row raises ``InvalidEvent``."""
    rows: list[SeedRow] = []
    seen: set[str] = set()
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) < len(REQUIRED_COLUMNS):
            raise InvalidEvent(
                f"{path} line {number}: expected "
                "SOURCE<TAB>LABEL<TAB>OWNER<TAB>TITLE<TAB>DUE"
            )
        if len(fields) > len(COLUMNS):
            raise InvalidEvent(
                f"{path} line {number}: too many columns; TITLE and DUE may be "
                "empty but a row has at most five fields"
            )
        fields += [""] * (len(COLUMNS) - len(fields))
        values = dict(zip(COLUMNS, fields))
        # The identity columns are slugs, so stray spaces are a mistake, not data.
        for column in REQUIRED_COLUMNS:
            values[column] = values[column].strip()
            if not values[column]:
                raise InvalidEvent(f"{path} line {number}: {column} is required")
        values["due"] = values["due"].strip()
        values["title"] = values["title"].strip()
        if values["source"] in seen:
            raise InvalidEvent(
                f"{path} line {number}: source '{values['source']}' appears twice; "
                "the source is the idempotency key"
            )
        seen.add(values["source"])
        rows.append(SeedRow(**values))
    return rows


def load(path) -> list[SeedRow] | None:
    """Read and parse the seed file; ``None`` when the file does not exist.

    A missing file is skipped with a note by the caller: a deployment without
    the seed file is still a valid deployment, just without the recovery copy.
    """
    path = Path(path)
    if not path.exists():
        return None
    if not path.is_file():
        raise InvalidEvent(f"seed path {path} is not a regular file")
    return parse(path.read_text(encoding="utf-8"), path=str(path))


def apply(store, rows: list[SeedRow], *, entity: str, actor: str = SEED_ACTOR) -> dict:
    """Write each rule as an `item.opened` in ``entity``; idempotent per source.

    The store's unique ``(entity, source)`` already makes a repeated open return
    the original event, so a re-run creates nothing twice. The count before and
    after tells created from kept without a second lookup.
    """
    created: list[str] = []
    kept: list[str] = []
    for row in rows:
        before = store.count_events(entity)
        event = store.append_event(
            entity=entity,
            actor=actor,
            type="item.opened",
            data=row.data(),
            source=row.source,
        )
        if store.count_events(entity) > before:
            created.append(row.source)
        else:
            kept.append(row.source)
        if event.get("item") is None:  # pragma: no cover - an open always has one
            raise InvalidEvent(f"seed row {row.source} did not open an item")
    return {
        "ok": True,
        "entity": entity,
        "actor": actor,
        "rows": len(rows),
        "created": created,
        "kept": kept,
    }


__all__ = ["SEED_ACTOR", "SeedRow", "parse", "load", "apply", "COLUMNS"]
