-- 0004_hardening.sql
-- Fixes from the M1+M2 verification report (pins 480235a, 989e50c).
--
-- F1: item identity must be unambiguous. `items` is rebuilt so its primary key
--     is (entity, item) and `item` is explicitly UNIQUE, so one item id can
--     never exist in two entities. `items` is a disposable projection, so the
--     rows are copied across for a live database and the service would rebuild
--     them anyway.
-- F2: the caller idempotency key is scoped to the entity, not global, so a key
--     reused across entities cannot make entity B's open return entity A's
--     event. Old index: events(actor, idem). New: events(entity, actor, idem).

-- F1 ------------------------------------------------------------------------
ALTER TABLE items RENAME TO items_old;

CREATE TABLE items (
    item          TEXT NOT NULL,
    entity        TEXT NOT NULL REFERENCES entities(entity),
    status        TEXT NOT NULL CHECK (status IN ('open', 'blocked', 'closed', 'dropped')),
    label         TEXT,
    title         TEXT,
    owner         TEXT,
    due           TEXT,
    kind          TEXT,
    source        TEXT,
    created_seq   INTEGER NOT NULL,
    last_seq      INTEGER NOT NULL,
    last_hash     TEXT,
    rev           INTEGER NOT NULL,
    superseded_by TEXT,
    PRIMARY KEY (entity, item),
    UNIQUE (item)
);

INSERT INTO items
    (item, entity, status, label, title, owner, due, kind, source,
     created_seq, last_seq, last_hash, rev, superseded_by)
SELECT
    item, entity, status, label, title, owner, due, kind, source,
    created_seq, last_seq, last_hash, rev, superseded_by
FROM items_old;

DROP TABLE items_old;

CREATE INDEX items_entity_status_idx ON items(entity, status);
CREATE INDEX items_owner_idx ON items(owner);

-- F2 ------------------------------------------------------------------------
DROP INDEX IF EXISTS events_actor_idem_uq;
CREATE UNIQUE INDEX events_entity_actor_idem_uq
    ON events(entity, actor, idem) WHERE idem IS NOT NULL;
