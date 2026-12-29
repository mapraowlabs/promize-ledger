# promize.ai Commitment Ledger

A local, append-only register of commitments: one SQLite file, a single writer
and a localhost HTTP MCP surface. Open, transition and close items; every change
is sealed into a hash chain with tamper evidence; reads are capped and paged.
The engine also serves its own read-only viewer on the same loopback listener,
built from the shared `viewer/` package. Python 3 standard library only; no
third-party dependencies.

## Quickstart

On a fresh Linux box with systemd, one line installs the engine and the
prebuilt viewer, then tells you the one config edit it needs:

```sh
curl -fsSL https://github.com/mapraowlabs/promize-ledger/releases/latest/download/install.sh | sudo bash
```

The bootstrap `install.sh` prints progress, downloads the versioned payload
(`promize-ledger-<ver>.tar.gz`) and its `.sha256` from the same release,
verifies the checksum and refuses to continue on a mismatch (fail closed),
extracts to a temp dir and runs the payload's `ops/install.sh`. It ends with the
viewer URL `http://127.0.0.1:8787/app/` and the required `[admin] principals`
edit. It is idempotent: run it again to update. The payload carries the engine
and the prebuilt viewer, so an end user needs no Node.

Release tag scheme: `vX.Y.Z` is a ledger release (the engine plus the bundled
viewer) cut by `.github/workflows/release.yml`; `viewer-vX.Y.Z` is a viewer
source pin for the separate `promize-cloud` repo and does not cut a ledger
release. `install.sh` accepts a version with either prefix and defaults to
`releases/latest`.

Cautious users can download and read the installer first:

```sh
curl -fsSL -o install.sh https://github.com/mapraowlabs/promize-ledger/releases/latest/download/install.sh
less install.sh
sudo bash install.sh
```

To pin a version by hand, set `PROMIZE_VERSION` (either `v0.1.0` or `0.1.0`),
or `PROMIZE_TAG=v0.1.0` for a full tag; both default to the latest release.

Run the engine from a checkout instead (no release download):

```sh
cp config/ledger.example.toml config/ledger.toml
python3 -m ledger --config config/ledger.toml
```

Build the viewer bundle from source (the release already ships it; the engine
runs without it):

```sh
cd viewer && npm ci && npm run build:local   # installs into ../ledger/ui_dist
```

See `ops/README.md` for operations and release packaging, and
`docs/local-viewer-api.md` for the viewer's read-only API contract. Never
commit secrets, live data or keys; the build guard fails on them.

## Layout

```
install.sh         release bootstrap installer (the published install.sh asset)
ledger/            package (Python 3 + sqlite3, stdlib only)
  access.py        M2 keys, roles, entity scoping, call log
  approval.py      M4 approval-token format, issuer, verifier, key file
  approval_cli.py  M4 local issuer CLI (keygen / issue)
  canonical.py     canonical JSON v1 and the event seal
  config.py        TOML config + LEDGER_DB override
  cursor.py        opaque cursors for paged reads
  admin_cli.py     M5 local admin CLI (entities, principals, roles, keys)
  db.py            connection helpers (WAL, fsync, 0600, read-only)
  errors.py        typed refusals
  ids.py           sortable ids and UTC timestamps
  migrations.py    numbered, checksummed migration runner
  ops.py           M5 online backup, restore drill, daily anchor
  ops_cli.py       M5 ops CLI (backup / restore-drill / anchor)
  rules.py         closed event-type list, validation, projection fold
  server.py        M3 localhost HTTP MCP surface
  store.py         append-only store, chain, projection, verify_chain
  writerlock.py    M5 cross-process single-writer lock
  view.py          read-only /app bundle + /api served by the engine; `view` command
  __main__.py      python -m ledger
migrations/        NNNN_*.sql, applied once and never edited
config/            ledger.example.toml (dev example) and
                   ledger.service.toml (the installer's template)
ops/               M5 systemd units, installer, ops guide and package_release.sh
tests/             stdlib unittest suite
run_tests.sh       test runner
```

## Run the tests

```sh
./run_tests.sh          # or: make test
```

## Milestones

M0 (scaffold), M1 (core store), M2 (access), M3 (localhost HTTP MCP surface),
M4 (approval token), M5 (ops), M6 (single-writer trial, `stats`, install gates),
M7 (fleet trial: fleet provisioning, read receipt on write, trial report, reset)
and M8 (shared `entity:all` scope, read before acting, fleet-rules seed) are
built. See `ops/README.md` for install and operations.

## Run the MCP server

```sh
python -m ledger --config config/ledger.toml
# tools: open, transition, close, list_open, get, list_items, list_entities,
#        approvals, batch_verify, verify_chain, whoami, backup_status, stats,
#        trial_report, rename_entity (admin)
```

Loopback only. The key goes in `Authorization: Bearer <secret>`. `open,
transition, close, list_open, get` and `batch_verify` also accept
`scope=all`: the neutral shared entity for fleet rules (M8), readable by every
fleet principal and writable only by writers of the entities listed in
`[shared_scope] write_entities` (empty by default, so none until the operator
lists them).

On `open` and on `transition item.owner_set`, `owner` must resolve to a live
principal that holds a writer or reader role in the item's entity; an unknown,
ambiguous or foreign owner is refused with a typed `OwnerNotMember` error, and
any writer of the entity may reassign to another member.

## The local read-only viewer

The engine serves its own viewer on the same loopback listener as `/mcp`
(default `127.0.0.1:8787`). It is **not** `promize-cloud` (the hosted Next.js
product with login): a local install already has the box and the database, so
the viewer opens directly with no sign-in. Running a command does not start a
second server: the viewer is a prebuilt static bundle served as GET routes on
the engine that already owns the database, which is what lets it run where the
service runs. It uses the **same paths as the hosted app**, so only the host
differs: the app at `/app`, its hashed assets under `/_next`, other top-level
asset directories the export ships (such as `/brand`), and a read-only JSON API
under `/api`.

```sh
python3 -m ledger view            # print the viewer URL
python3 -m ledger view --open     # ... and open it in the default browser
# -> http://127.0.0.1:8787/app/
```

`view` starts nothing. It checks that the service is up, prints the URL and
exits 0; if the service is not running it prints a clear message and exits 2.
Start `promize-ledger.service` first. There is no authentication, no key and no
secret. Access is gated by the machine: the engine checks the peer address on
every viewer request and returns 403 for anything that is
not `127.0.0.1`/`::1`. `/` redirects to `/app/`; `/mcp` is unchanged. Every GET
except `/mcp` and `/api` is a static-bundle request, so a new top-level asset
directory needs no engine change.

The bundle is built by the `viewer/` package in this repository. Its
`build:local` installs the bundle into this engine's `ledger/ui_dist/`:

```sh
cd viewer && npm ci && npm run build:local   # no separate copy step
```

If the bundle is not installed, `/app` answers a plain page pointing at
`ops/README.md`, never a stack trace and never a 500. There is no snapshot copy and no
temp directory. The viewer is strictly read-only: a pass over every page and
every API endpoint writes no row, no `call_log` row and no audit row, and the
backups directory is untouched. The API contract is
`docs/local-viewer-api.md`; it is SELECT-only through the store helpers
and never goes through the access layer, so it logs nothing.

M7 adds a **read receipt** on write: a writer's `open`, `transition`, `close` or
`batch_verify` is refused (`ReadReceiptRequired`) unless the same principal
logged a successful `list_open`, `list_items` or `get` in the same entity
within `[read_receipt] window_seconds` (default 900). With `require_shared`
(M8, default on) the write also needs a recent successful `list_open`,
`list_items` or `get` against the shared entity `all`. Reads are never gated, and the check touches no event
or chain.

## Approvals (gated actions)

```sh
python -m ledger.approval_cli keygen --key-file config/approval.key
python -m ledger.approval_cli issue --key-file config/approval.key \
  --entity ent_x --item itm_y --type payment.authorised \
  --approver prn_boss --action '{"amount": 12400}'
```

The ledger never issues tokens; it verifies and consumes them. Gated types are
`payment.*`, `signature.*` and `message.*` as `authorised`, then `executed` or
`failed`.

## Ops (M5–M7)

```sh
python -m ledger.ops_cli backup        --config config/ledger.toml
python -m ledger.ops_cli restore-drill --config config/ledger.toml
python -m ledger.ops_cli verify-backup --config config/ledger.toml --backup <file>
python -m ledger.ops_cli anchor        --config config/ledger.toml
python -m ledger.ops_cli trial-report  --config config/ledger.toml --dest <file.md>
```

One process owns the database via a cross-process writer lock; a second writer
process is refused. The service unit, installer, backup/anchor timers and key
provisioning are documented in `ops/README.md`. Backups use SQLite's online
backup API, never a live file copy.

Two configs ship and they are not interchangeable. `config/ledger.example.toml`
is the annotated dev example with relative paths, for running from a checkout
(copy it to `config/ledger.toml`). `config/ledger.service.toml` is the install
template with absolute paths and is what `ops/install.sh` puts at
`/etc/promize/ledger.toml` on a first install: the unit's
`WorkingDirectory=/opt/promize` would otherwise resolve relative paths under the
read-only code tree, where the approval key is not. After the first install,
replace the `[admin] principals` placeholder in the live file with the
operator's real `prn_...` id, and check `[shared_scope] write_entities` against
the fleet.

## Design notes

Decisions the original plan did not cover include the empty-string `prev`
sentinel, the opaque version token, full-projection rebuild per append, and the
reserved approval-type prefixes.

## License

Licensed under the GNU Affero General Public License, version 3 only
(`AGPL-3.0-only`). See [LICENSE](LICENSE). Copyright (C) 2026 Mapraow Labs.

## Security

Report a vulnerability privately through the repository's **Security** tab; do
not open a public issue. See [SECURITY.md](SECURITY.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
