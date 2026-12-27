-- 0005_approvals.sql
-- M4: consumed approval nonces. The nonce primary key is what makes a token
-- single-use: the ledger inserts the nonce inside the same write transaction as
-- the gated event, so a replay fails and a rolled-back write leaves the nonce
-- unconsumed. Append-only, like the event log.

CREATE TABLE approval_nonces (
    nonce       TEXT PRIMARY KEY,
    entity      TEXT NOT NULL,
    item        TEXT,
    type        TEXT NOT NULL,
    approver    TEXT NOT NULL,
    consumed_at TEXT NOT NULL,
    event_id    TEXT NOT NULL
);

CREATE INDEX approval_nonces_entity_idx ON approval_nonces(entity, item);

CREATE TRIGGER approval_nonces_no_update BEFORE UPDATE ON approval_nonces
BEGIN
    SELECT RAISE(ABORT, 'approval_nonces is append-only');
END;

CREATE TRIGGER approval_nonces_no_delete BEFORE DELETE ON approval_nonces
BEGIN
    SELECT RAISE(ABORT, 'approval_nonces is append-only');
END;
