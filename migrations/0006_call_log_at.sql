-- M6 `stats`: the aggregate reads `call_log` by a time window and groups by a
-- time bucket. The only existing index, call_log_entity_at_idx, is
-- entity-prefixed, so it cannot serve a window that spans entities (the
-- coordinator view). Without this index the window query is a full table scan
-- that grows with history; with it SQLite scans only the rows in the window.
CREATE INDEX call_log_at_idx ON call_log(at);
