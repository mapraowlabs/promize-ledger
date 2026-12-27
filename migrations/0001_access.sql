-- 0001_access.sql
-- Entities, principals, entity membership, keys, the call log and the admin
-- audit. Access is built in M2; the schema ships in M0 so history never has to
-- be re-attributed when keys arrive.
--
-- Append-only policy: call_log and admin_audit reject every UPDATE and DELETE.

CREATE TABLE entities (
    entity      TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    policy      TEXT NOT NULL DEFAULT '{}',
    created_at  TEXT NOT NULL,
    created_by  TEXT NOT NULL,
    revoked_at  TEXT
);

CREATE TABLE principals (
    principal   TEXT PRIMARY KEY,
    kind        TEXT NOT NULL CHECK (kind IN ('agent', 'human')),
    name        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    created_by  TEXT NOT NULL,
    disabled_at TEXT
);

-- Many-to-many: a principal (human owner, agent) can belong to several
-- entities, and holds a role per entity.
CREATE TABLE entity_principals (
    entity      TEXT NOT NULL REFERENCES entities(entity) ON DELETE CASCADE,
    principal   TEXT NOT NULL REFERENCES principals(principal) ON DELETE CASCADE,
    role        TEXT NOT NULL CHECK (role IN ('writer', 'reader', 'coordinator')),
    granted_at  TEXT NOT NULL,
    granted_by  TEXT NOT NULL,
    revoked_at  TEXT,
    PRIMARY KEY (entity, principal, role)
);

-- A key binds (principal, entity, role). entity is NULL only for the global
-- coordinator scope. Only a hash of the secret is stored.
CREATE TABLE keys (
    key_id      TEXT PRIMARY KEY,
    principal   TEXT NOT NULL REFERENCES principals(principal),
    entity      TEXT REFERENCES entities(entity),
    role        TEXT NOT NULL CHECK (role IN ('writer', 'reader', 'coordinator')),
    secret_hash TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    created_by  TEXT NOT NULL,
    expires_at  TEXT,
    revoked_at  TEXT,
    grace_until TEXT
);

CREATE INDEX keys_principal_idx ON keys(principal);

CREATE TABLE call_log (
    call_id      TEXT PRIMARY KEY,
    at           TEXT NOT NULL,
    caller       TEXT,
    principal    TEXT,
    entity       TEXT,
    routine_run  TEXT,
    tool         TEXT,
    purpose      TEXT,
    outcome      TEXT NOT NULL DEFAULT 'ok',
    result_count INTEGER,
    reason       TEXT
);

CREATE INDEX call_log_entity_at_idx ON call_log(entity, at);

CREATE TABLE admin_audit (
    audit_id TEXT PRIMARY KEY,
    at       TEXT NOT NULL,
    actor    TEXT NOT NULL,
    action   TEXT NOT NULL,
    scope    TEXT,
    key_id   TEXT,
    detail   TEXT
);

CREATE INDEX admin_audit_at_idx ON admin_audit(at);

CREATE TRIGGER call_log_no_update BEFORE UPDATE ON call_log
BEGIN
    SELECT RAISE(ABORT, 'call_log is append-only');
END;

CREATE TRIGGER call_log_no_delete BEFORE DELETE ON call_log
BEGIN
    SELECT RAISE(ABORT, 'call_log is append-only');
END;

CREATE TRIGGER admin_audit_no_update BEFORE UPDATE ON admin_audit
BEGIN
    SELECT RAISE(ABORT, 'admin_audit is append-only');
END;

CREATE TRIGGER admin_audit_no_delete BEFORE DELETE ON admin_audit
BEGIN
    SELECT RAISE(ABORT, 'admin_audit is append-only');
END;
