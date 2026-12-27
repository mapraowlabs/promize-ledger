-- 0002_events.sql
-- The append-only event log and the typed event_items relation for batches.
--
-- Guarantees enforced here, below the service:
--   * UPDATE and DELETE on events/event_items are refused;
--   * a chain just cannot fork: UNIQUE(entity, prev) plus a trigger that
--     requires prev to be the entity's current head (empty for the first);
--   * an open is unique on (entity, source) so a retry cannot create a second
--     item, and every write can carry a caller idempotency key.
--
-- `prev` is the empty string for an entity's first event (never NULL), so the
-- UNIQUE constraint has something to compare instead of treating NULLs as
-- distinct.

CREATE TABLE events (
    seq      INTEGER PRIMARY KEY,          -- global monotonic order
    id       TEXT NOT NULL UNIQUE,         -- evt_...
    at       TEXT NOT NULL,                -- UTC, server clock
    v        INTEGER NOT NULL,             -- event schema version
    entity   TEXT NOT NULL REFERENCES entities(entity),
    item     TEXT,                         -- NULL on batch events
    actor    TEXT NOT NULL,                -- principal, resolved from the key
    type     TEXT NOT NULL,                -- closed list, checked in Rules
    data     TEXT NOT NULL,                -- canonical JSON object
    source   TEXT,                         -- unique per entity on opens
    idem     TEXT,                         -- caller idempotency key
    prev     TEXT NOT NULL,                -- previous hash in this entity chain
    hash     TEXT NOT NULL,                -- canonical seal over the row
    approval TEXT,                         -- signed token (M4); sealed
    UNIQUE (entity, prev)
);

CREATE INDEX events_entity_seq_idx ON events(entity, seq);
CREATE INDEX events_item_seq_idx ON events(item, seq);
CREATE UNIQUE INDEX events_entity_source_uq
    ON events(entity, source) WHERE source IS NOT NULL;
CREATE UNIQUE INDEX events_actor_idem_uq
    ON events(actor, idem) WHERE idem IS NOT NULL;

CREATE TABLE event_items (
    event_id         TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    item_id          TEXT NOT NULL,
    expected_version TEXT,          -- opaque token issued by a read, not "rev"
    PRIMARY KEY (event_id, item_id)
);

CREATE INDEX event_items_item_idx ON event_items(item_id);

CREATE TRIGGER events_no_update BEFORE UPDATE ON events
BEGIN
    SELECT RAISE(ABORT, 'events is append-only');
END;

CREATE TRIGGER events_no_delete BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'events is append-only');
END;

-- Chain continuity: the first event for an entity must have prev = '', and any
-- later event must extend the current head. A second writer trying to fork is
-- aborted here even if it bypasses the service.
CREATE TRIGGER events_chain_guard BEFORE INSERT ON events
BEGIN
    SELECT CASE
        -- Sentinel gen: prev = '' (never NULL), so UNIQUE(entity, prev) permits
        -- exactly one genesis row per entity and a second is aborted here.
        WHEN NEW.prev = '' AND EXISTS (
            SELECT 1 FROM events WHERE entity = NEW.entity
        ) THEN RAISE(ABORT, 'chain: first event for an entity must have empty prev')
        WHEN NEW.prev <> '' AND NEW.prev <> (
            SELECT hash FROM events WHERE entity = NEW.entity
            ORDER BY seq DESC LIMIT 1
        ) THEN RAISE(ABORT, 'chain: prev must be the current entity head')
    END;
END;

CREATE TRIGGER event_items_no_update BEFORE UPDATE ON event_items
BEGIN
    SELECT RAISE(ABORT, 'event_items is append-only');
END;

CREATE TRIGGER event_items_no_delete BEFORE DELETE ON event_items
BEGIN
    SELECT RAISE(ABORT, 'event_items is append-only');
END;
