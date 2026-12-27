# Local viewer API contract

The read-only JSON API that the local viewer's static bundle calls. The engine
implements it in `ledger/view.py` (`serve_api`); the `viewer/` package is its
only client. This document is the contract: the engine serves exactly these
paths, parameters and shapes, and the UI sends nothing else.

Scope: the local viewer is the single-user viewer on the machine that holds the
ledger. It is reached from loopback only, holds no key, has no session, and can
read every entity in the local database. Nothing here widens ledger access for
a web login: the hosted cloud product keeps its Supabase shell and its own
per-key reads, and never calls these paths.

## Rules

- **GET only.** Any other method gets `405` with `Allow: GET`.
- **Loopback only.** The door (`server.py`) answers `403` to a non-loopback peer
  before dispatch, for the bundle and the API alike. The API reads no header,
  no cookie, no key and no `Authorization` value.
- **Read-only.** Every endpoint is SELECT-only. No endpoint writes a row, a
  `call_log` row, an audit row, a backup or a temp file. A full page load must
  leave row counts, chain heads and `call_log` unchanged.
- **No cache.** Every response carries `Cache-Control: no-store`.
- **Content type.** `application/json; charset=utf-8`, compact separators,
  UTF-8, and `default=str` for SQLite values so a timestamp is always a string.
- **No reflection.** A response never echoes a request path, an exception
  message, a stack trace or a key. The only filesystem path in any response is
  the operator's own `database_path` in `/api/meta`, which the local install
  panel shows; no other endpoint returns a path, and a backup path is never
  returned at all.

## Errors

One envelope for every non-2xx JSON response:

```json
{ "error": { "code": "bad_request", "message": "status must be open, closed or all" } }
```

| Status | `code`               | When                                                        |
| ------ | -------------------- | ----------------------------------------------------------- |
| 400    | `bad_request`        | A query parameter fails validation (see each endpoint)       |
| 404    | `not_found`          | Unknown `/api/...` path, or an item id that does not exist   |
| 405    | `method_not_allowed` | Not a GET (also send `Allow: GET`)                           |
| 500    | `internal`           | A store read raised. Fixed message, nothing else leaked      |

A `message` is short, fixed and safe to display. The UI shows it in a ledger
error card; it never renders a stack trace.

## Query parsing

`serve_api(ctx, raw_path, query)` receives the path without `?` and the raw
query string. Parse with `urllib.parse.parse_qs`, then validate:

- An unknown parameter is ignored (not an error).
- A parameter given twice uses the first value.
- Integers are `int(value)` in a `try`, and out-of-range is `400`.

Limits are capped, never clamped silently into a wrong page: `limit > 500` is
`400`, `limit < 1` is `400`, and a non-integer is `400`. The UI sends values it
computed, so a refusal means a UI bug worth seeing.

## Endpoints

### `GET /api/meta`

Who and what this viewer is, plus the roll-up counts. No parameters. This is
also the version handshake: the engine carries the contract version here and
the bundle checks it before rendering anything.

```json
{
  "api_version": 1,
  "viewer": "local",
  "read_only": true,
  "scope": "all entities",
  "entities": ["acme", "globex"],
  "counts": { "open": 7, "closed": 12, "total": 19, "events": 128 },
  "engine_version": "0.1.0",
  "database_path": "/var/lib/promize/ledger.db",
  "generated_at": "2025-12-26T16:40:12.418Z"
}
```

- `api_version` is the bundle/API contract version. It is the version marker:
  the bundle compares it with the version it was built against and, on a
  mismatch, shows one plain sentence and stops instead of half-rendering. Bump
  it when any shape here changes.
- `engine_version` is the running engine's own version (`ledger.__version__`,
  the same value its MCP `serverInfo` reports), shown in the local install
  panel. `database_path` is the ledger file the engine is reading, shown
  read-only in the same panel.
- `entities` from `store.list_entities()`, sorted by the store. An `entity`
  parameter resolves through `resolve_entity_ref`, so the live name works too
  and an unknown or revoked reference is a `400`.
- `counts` are the fleet roll-up for the install panel; `events` is the row
  count in `events`.
- `generated_at` is the moment of the response, ISO 8601 UTC with milliseconds.
- The local viewer has no principal or role to show: it is the machine's own
  operator, so the UI prints a fixed "Local viewer / all entities" label and
  does not fetch an identity. Do not invent a principal id here.

Helpers: `list_entities`, `item_counts_by_entity`, `count_events`.

### `GET /api/items`

The items list and the overview's "still open" card.

| Parameter | Type   | Default | Rules                                            |
| --------- | ------ | ------- | ------------------------------------------------ |
| `status`  | string | `open`  | one of `open`, `closed`, `all`; anything else 400 |
| `entity`  | string | none    | ref or live name; unknown or revoked 400         |
| `after`   | string | none    | an item id; returns items with `item > after`    |
| `limit`   | int    | `100`   | `1..500`                                         |

```json
{
  "status": "open",
  "limit": 100,
  "items": [
    {
      "item": "itm_01J8Z9K3",
      "entity": "acme",
      "status": "open",
      "label": "Invoice",
      "title": "Q4 invoice to Acme",
      "owner": "ops",
      "due": "2025-12-31",
      "kind": "obligation",
      "source": "email",
      "created_seq": 41,
      "version_token": "v1.9f2c..."
    }
  ],
  "next_cursor": "itm_01J8Z9K3",
  "truncated": true
}
```

- `status=all` means no status filter; `open` and `closed` map to the stored
  status value. `blocked` and `dropped` are reachable only through `all`.
- Ordering is `item` ascending (one global order for cursors). Use
  `list_items_page(entity=..., status=..., after=..., limit=limit + 1)` and drop
  the extra row: `truncated` is true when it existed, and `next_cursor` is then
  the `item` of the last row kept (otherwise `null`).
- Item fields are the `items` projection columns plus `version_token`
  (`_item_view`). Extra columns (`last_seq`, `last_hash`, `rev`,
  `superseded_by`) may be present; the UI ignores them. `version_token` is
  informational only: the viewer never transitions an item, so it is never
  replayed to the engine.
- A null `label`, `title`, `due` or `source` stays JSON `null`, not `""`.

Helpers: `list_items_page`, `item_counts_by_entity`, `resolve_entity_ref`.

### `GET /api/items/{item}`

One item with its history.

| Parameter      | Type | Default | Rules    |
| -------------- | ---- | ------- | -------- |
| `events_limit` | int  | `100`   | `1..500` |

```json
{
  "item": { "item": "itm_01J8Z9K3", "entity": "acme", "status": "open", "label": "Invoice", "title": null, "owner": "ops", "due": "2025-12-31", "kind": "obligation", "source": "email", "created_seq": 41, "version_token": "v1.9f2c..." },
  "events": [
    { "seq": 41, "id": "evt_01J8Z9M1", "at": "2025-12-20T09:12:44.000Z", "entity": "acme", "item": "itm_01J8Z9K3", "actor": "agent-01", "type": "item.recorded", "data": { "owner": "ops", "due": "2025-12-31" }, "source": "mcp" }
  ],
  "truncated": false
}
```

- An unknown item id is `404` with the error envelope; the UI shows "Not found",
  not an error card.
- `events` are the item's events in `seq` ascending, `limit + 1` fetched so
  `truncated` is exact.
- An event is `_row_to_event` minus the chain internals: return `seq`, `id`,
  `at`, `entity`, `item`, `actor`, `type`, `data`, `source` and `approval`
  (null when absent). Drop `prev`, `hash`, `v` and `idem` from this endpoint:
  they are noise here, and `/api/chain` is where integrity is shown.
- `data` is the decoded JSON object, never a JSON string inside JSON.
- Never include an approval token: it is not stored, and this API has no
  write path to replay.

Helpers: `get_item`, `list_events(item=..., limit=...)`.

### `GET /api/entities`

The fleet-wide entity list with per-entity counts and chain heads.

```json
{
  "entities": [
    {
      "entity": "acme",
      "name": "Acme s.r.o.",
      "policy": "closed",
      "created_at": "2025-11-02T10:00:00.000Z",
      "revoked_at": null,
      "open": 4,
      "closed": 9,
      "total": 13,
      "chain_head": "9f2c1d..."
    }
  ],
  "generated_at": "2025-12-26T16:40:12.418Z"
}
```

- Rows from `list_entities_detail()`; `open`, `closed` and `total` from
  `item_counts_by_entity()` with zeros supplied for an entity that has no
  items. `total` includes `blocked` and `dropped`, so `open + closed <= total`.
- `chain_head` is `store.chain_head(entity)`, which returns `""` for an entity
  with no events: map that empty string to JSON `null`, so the UI can tell "no
  events yet" from a real head. It is an opaque hash: the UI truncates it for
  display and links to `/api/chain` for the verdict.
- No policy change, no rename, no revoke: this endpoint never writes.

Helpers: `list_entities_detail`, `item_counts_by_entity`, `chain_head`.

### `GET /api/chain`

The chain verification verdict, straight from the store.

| Parameter | Type   | Default | Rules                     |
| --------- | ------ | ------- | ------------------------- |
| `entity`  | string | none    | ref or live name; unknown or revoked 400 |

```json
{
  "ok": true,
  "checked": 128,
  "entities": 2,
  "problems": [],
  "generated_at": "2025-12-26T16:40:12.418Z"
}
```

- `verify_chain(entity=...)` returns `ok`, `checked`, `entities` and
  `problems`; pass them through unchanged. A problem keeps `entity`, `seq`,
  `problem` and, when present, `expected` and `actual`.
- `problems` is capped at 50 entries and `problems_truncated: true` is added
  when more were found, so one badly broken chain cannot produce a huge body.
- Verification is a read. It must not repair, rebuild or re-seal anything.

Helper: `verify_chain`.

### `GET /api/approvals`

The gated-action queue and the consumed-approval history.

| Parameter | Type   | Default | Rules                     |
| --------- | ------ | ------- | ------------------------- |
| `entity`  | string | none    | ref or live name; unknown or revoked 400 |

```json
{
  "pending": [
    { "seq": 77, "id": "evt_01J8ZA2", "at": "2025-12-22T11:03:10.000Z", "entity": "acme", "item": "itm_01J8Z9K3", "actor": "agent-01", "type": "payment.authorised", "data": { "amount": 1200, "currency": "EUR" } }
  ],
  "history": [
    { "event_id": "evt_01J8ZA1", "entity": "acme", "item": "itm_01J8Z9K3", "type": "payment.authorised", "approver": "reviewer", "consumed_at": "2025-12-22T11:04:02.000Z" }
  ],
  "problems": [],
  "generated_at": "2025-12-26T16:40:12.418Z"
}
```

- `pending` from `pending_approvals(entity=...)`, each row reduced to the fields
  above (the queue is derived from the log: an `*.authorised` event with no
  matching `*.executed` or `*.failed`). Drop `prev`, `hash`, `v`, `idem` and
  `approval`.
- `history` from `approval_history(entity=...)`, passed through: it is the
  append-only audit row, and it holds no token.
- The viewer is read-only. It exposes no endpoint that authorises, approves,
  executes, denies or cancels anything, and the UI has no button for one. A
  future write path is not part of this contract.

Helpers: `pending_approvals`, `approval_history`.

### `GET /api/events`

The raw event feed, for the chain page's "recent events" list and for paging.

| Parameter   | Type   | Default | Rules                              |
| ----------- | ------ | ------- | ---------------------------------- |
| `entity`    | string | none    | ref or name; unknown or revoked 400 |
| `item`      | string | none    | an item id; unknown is not an error |
| `after_seq` | int    | `0`     | `>= 0`; negative 400               |
| `limit`     | int    | `100`   | `1..500`                           |

```json
{ "events": [], "next_seq": 128, "truncated": false }
```

- Same event reduction as `/api/items/{item}`; order is `seq` ascending.
- `next_seq` is the `seq` of the last event returned, or `after_seq` when the
  page was empty, so the client can page by passing it back unchanged.

Helper: `list_events`.

### `GET /api/backups`

The latest backup file and whether it is a faithful copy of this ledger. No
parameters. This is the only endpoint that reads a file other than the live
database, and it reads both files read-only.

```json
{
  "ok": true,
  "backup": { "name": "ledger-20251226T100000Z.db", "at": "2025-12-26T10:00:00.000Z", "bytes": 40960 },
  "chain": {
    "ok": true,
    "entities": ["acme", "globex"],
    "heads": { "acme": "9f2c1d...", "globex": "77ab30..." },
    "counts": { "acme": 41, "globex": 12 },
    "problems": [],
    "by_entity": {},
    "checked": 53
  },
  "verified": { "ok": true, "content_matches": true, "backup_version": 6, "live_version": 6, "problems": [] },
  "reason": null,
  "generated_at": "2025-12-26T16:40:12.418Z"
}
```

With no backup installed the body is the same shape with the file parts empty:

```json
{ "ok": false, "backup": null, "chain": null, "verified": null, "reason": "no backup found", "generated_at": "2025-12-26T16:40:12.418Z" }
```

- The file is `ops.latest_backup(config.backup_dir)`: the newest `ledger-*.db`
  by mtime. No backup directory, no files in it, or an unreadable directory
  gives the null shape with `ok: false` and **HTTP 200**: a missing backup is a
  fact about the install, not a bad request. `404` stays reserved for an unknown
  path or item.
- `backup` is `{name, at, bytes}` taken from `ops.backup_status`: the file name,
  its UTC mtime to the millisecond, its size. Its `path` field is dropped, and
  the backup directory is never named, here or in `reason`.
- `chain` is `ops.chain_report` verbatim over the backup file, opened
  `immutable=1`: per-entity `heads` and `counts`, `checked`, `problems`,
  `by_entity`. `entities` is the entity set read from that file.
- `verified` is `ops.verify_backup(latest, config.db_path, immutable_backup=True)`
  reduced to `ok`, `content_matches`, `backup_version`, `live_version`,
  `problems`. `problems` is capped at 50 entries with `problems_truncated: true`
  when more were found.
- `reason` is `null` on success, else one sentence from a closed set: "no backup
  found", "backup could not be read", "backup does not match the live ledger".
  It never carries `verify_backup`'s `error` string or `access.backup_status`'s
  f-string, because both embed absolute paths. When a backup exists and fails,
  the detail is in `verified.problems`, which names entities and counts only.
- Read-only: the backup opens `immutable=1`, the live file opens `mode=ro`, no
  writer lock is taken, no migration runs, no `call_log` row is written. A
  failed read of the backup is `ok: false`; `500` is kept for "the live store
  itself could not be read".
- Not coordinator-gated. The local viewer holds no key and no principal, so call
  `ops` directly: routing through `access.backup_status` would refuse a
  non-coordinator and log a refusal row, which is a write this API must not make.
- The endpoint only reports. There is no restore, download, delete or "take a
  backup now" path, and the page has no button for one.

Helpers: `ops.latest_backup`, `ops.backup_status`, `ops.chain_report`,
`ops.verify_backup`.

### Not in this API

`/api/trial-report` and connection management are not part of v1: those pages
are stubs in the bundle, and connection management belongs to the cloud product.
Do not add an endpoint the UI does not call.

`/app/backups` is a local-only page: the cloud shell has no backups route, and
`/api/backups` above is its only data source. Until the local bundle ships that
page, nothing calls the endpoint, which is harmless.

## Bundle layout (confirmed)

The engine owns the paths; the viewer package ships the files. This is what the
local build must produce.

| Request                   | Served from                                   |
| ------------------------- | --------------------------------------------- |
| `GET /`                   | `302` to `/app/` (engine, no file needed)     |
| `GET /app`, `/app/...`    | `ledger/ui_dist/app/...` (see resolution below) |
| `GET /_next/...`          | `ledger/ui_dist/_next/...`                    |
| `GET /api/...`            | this document                                 |

Resolution for an `/app` path: the exact file, then `<path>.html`, then
`<path>/index.html`; an extensionless path that is none of those gets the app
shell (`ui_dist/app/index.html`, then `ui_dist/app.html`, then
`ui_dist/index.html`). A path with an extension that is not a file is a `404`.
No bundle installed means `/app` answers with the "viewer assets are not
installed" page, never a 500.

The matching build is a Next.js static export with `trailingSlash: true` and
`output: "export"`, built by `cd viewer && npm ci && npm run build:local`, which
copies `viewer/out/` to `ledger/ui_dist/`:

```
ledger/ui_dist/
  app/index.html                  entry, from out/app/index.html
  app/items/index.html            a route, from out/app/items/index.html
  app/items/<id>/index.html
  _next/static/...                chunks, CSS, fonts
```

Verified with a real export: `out/app/index.html` and `out/_next/static/**`, and
the HTML references its assets as absolute `/_next/static/...`, so no
`basePath` and no `assetPrefix` are needed and the `/_next` mapping above is
enough. `out/index.html`, `out/404.html` and the per-route `index.txt` RSC
payloads may also appear; the engine ignores what nothing asks for.

Two consequences worth knowing now:

- **No root `index.html` is shipped by the local build.** The engine already
  `302`s `/` to `/app/`, so a root page would only be dead weight. The shell
  fallback list tolerates one either way.
- **The bundle is app-only.** The marketing pages, `sign-in`, `auth/callback`
  and `middleware.ts` are cloud routes and are not part of the local export: a
  static export cannot contain a route handler, a middleware or a page that
  reads cookies at request time. The local pages therefore read the API above
  from the browser, not during server rendering, and the local shell needs no
  Supabase at build time.
