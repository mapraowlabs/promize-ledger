-- 0003_items.sql
-- The items projection. Mutable and disposable by design: every column here is
-- rebuilt from events, so DELETE and rebuild is always safe.

CREATE TABLE items (
    item          TEXT PRIMARY KEY,
    entity        TEXT NOT NULL REFERENCES entities(entity),
    status        TEXT NOT NULL CHECK (status IN ('open', 'blocked', 'closed', 'dropped')),
    label         TEXT,                    -- non-sensitive; safe to read across
    title         TEXT,                    -- entity-private
    owner         TEXT,
    due           TEXT,
    kind          TEXT,
    source        TEXT,
    created_seq   INTEGER NOT NULL,
    last_seq      INTEGER NOT NULL,        -- last event seq that touched this item
    last_hash     TEXT,                    -- hash of that event (binds the version token)
    rev           INTEGER NOT NULL,        -- number of events on this item (internal)
    superseded_by TEXT,
    UNIQUE (entity, item)
);

CREATE INDEX items_entity_status_idx ON items(entity, status);
CREATE INDEX items_owner_idx ON items(owner);
