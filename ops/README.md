# promize.ai ops

One process, one SQLite file, loopback only. Nothing here sends, pays, posts or
books anything; the anchor push hook is off unless a command is configured.

## Releases and packaging

The public install is one line, served from a GitHub release:

```sh
curl -fsSL https://github.com/mapraowlabs/promize-ledger/releases/latest/download/install.sh | sudo bash
```

`install.sh` at the repo root is the bootstrap published as the `install.sh`
release asset. It confirms Linux + systemd, re-execs through `sudo` when it is
not root, resolves the release tag, then downloads `promize-ledger-<ver>.tar.gz`
and its `.sha256` from the SAME release. It verifies the checksum and refuses on
a mismatch (fail closed), extracts to a temp dir and runs the payload's
`ops/install.sh`, then prints the `/app` URL and the required
`[admin] principals` edit. Re-running updates the install.

Build the payload locally:

```sh
ops/package_release.sh 0.1.0          # builds the viewer, writes dist/
ops/package_release.sh --skip-viewer  # engine-only payload (no Node)
```

`ops/package_release.sh` runs the viewer package's `build:local`
(`cd viewer && npm ci && npm run build:local`), assembles
`dist/promize-ledger-<ver>/` with `ledger/` (including the prebuilt
`ledger/ui_dist/`), `ops/`, `config/`, `migrations/`, `tests/`, `scripts/`, the
docs and `README.md`/`LICENSE`, then writes `dist/promize-ledger-<ver>.tar.gz`
and its `.sha256`. The engine stays Python-only; the viewer is a static payload,
so no Node is needed at install time.

Release tag scheme: `vX.Y.Z` is a ledger release (engine plus bundled viewer)
and `.github/workflows/release.yml` runs on those tags. `viewer-vX.Y.Z` is a
viewer source pin for the separate `promize-cloud` repo and is excluded, so it
does not cut a ledger release. The workflow runs the clean guard and the tests,
builds the payload, and uploads the tarball, its checksum and `install.sh` as
release assets with the workflow `GITHUB_TOKEN`. The version is the tag without
the leading `v` (`v0.1.0` -> `0.1.0`). `viewer/package-lock.json` is committed,
so `npm ci` is reproducible.

## What the installer does (host state)

`ops/install.sh` changes host state, so it needs root. It is idempotent: a
re-run reinstalls the files, then `systemctl enable` + `systemctl restart`
the service so new code is always picked up (the two timers keep
`enable --now`). `sudo ops/install.sh --restart-only` skips every file step
and only does `daemon-reload` plus the restart. Both print the three units'
`is-active`/`is-enabled` state at the end.

After any code change, re-run the plain installer as root so the code is copied
to `/opt/promize` and the service restarts; `--restart-only` is for
config-only changes.

The local viewer is a **separate build output, not Python source**: it is built
from the `viewer/` package in this repository by that package's `build:local`
(`cd viewer && npm ci && npm run build:local`). The build writes the static
bundle straight to this repo's `ledger/ui_dist/`; there is no separate copy
step. That directory is gitignored, so a clean engine clone or a packaged
release has none; the installer then prints a warning pointing at this file and
**still installs the engine and `/mcp`** (the ledger never depends on the UI). A
release that should carry the viewer must run that viewer build (or place an
equivalent bundle) at `ledger/ui_dist/` before running the installer;
`/app` then serves the bundle: its `/_next` assets, the app shell and any other
top-level asset directory the export ships (such as `brand/`). Without the bundle,
`/app` answers the "viewer assets are not installed" page, which also points
here.

The copied code is chmodded explicitly (`ops/set_tree_modes.sh`: directories
0755, files 0644, then `chmod -R a-w`) so it does not inherit this private
workspace's 0700/0600 modes, which once left the service user unable to read
its own package. Before restarting, the installer imports the package as the
`promize` user; after restarting it waits for `systemctl is-active` and a
semantic MCP probe (`ops/mcp_probe.py` sends a JSON-RPC `initialize` and
requires the server to name itself `promize-ai-ledger`). If either gate fails
it prints
`journalctl -u promize-ledger.service -n 40 --no-pager`, the resolved modes
under `/opt/promize`, and exits 1 instead of reporting a dead service as a
success.

A restart can apply a pending schema migration, so a **live database is backed
up first**: the installer starts `promize-ledger-backup.service` (the same
SQLite online backup the nightly unit runs, never a copy of a live WAL file). A
fresh-looking file is not enough: before the unit runs the installer records
every matching file, accepts only a `ledger-*.db` **new to this run** (name
absent before, mtime at or after the run started), then validates it read-only
with `ledger.ops_cli verify-backup` (`PRAGMA integrity_check` ok, ledger tables
present, migration version equal to the live database, and the same entities,
per-entity chain head and event count as the live ledger, so a valid backup from
a different ledger is refused; it also re-verifies each event's seal and `prev`
link, so an event altered below an unchanged head is refused; if the live
database cannot be read read-only it fails closed) and prints its path. A
candidate with a shared inode, or the same `st_dev`/`st_ino` as the live
database, is rejected as a hardlink, not a backup. A
first install has no database and skips the gate. If the backup fails, the
installer aborts before the service is touched and prints the backup unit's
journal; an unreadable backup directory goes through the same failure path. If
the readiness gate then fails, the error names the backup taken before the
restart as the restore source. The installer never restores on its own.

| Thing | Path / value |
|---|---|
| Service OS user | `promize` (system, nologin, home `/var/lib/promize`) |
| Code | `/opt/promize` (root-owned, not writable by the service) |
| Live config | `/etc/promize/ledger.toml` (0640 root:promize) |
| Approval key | `/etc/promize/approval.key` (0600 promize) |
| Database | `/var/lib/promize/ledger.db` (0600 promize) |
| Anchor file | `/var/lib/promize/anchors/anchors.jsonl` (append-only) |
| Backups | `/var/backups/promize/ledger-<UTC>.db` |
| Unit | `/etc/systemd/system/promize-ledger.service` |
| Timers | `promize-ledger-backup.timer` (03:30 UTC), `promize-ledger-anchor.timer` (04:00 UTC) |

If you are not root the script prints these steps and stops; it never invents a
workaround. Run it as root:

```sh
sudo ops/install.sh
```

The installer never clobbers an existing `/etc/promize/ledger.toml`. Two config
files ship and they are not interchangeable:

| File | What it is | Paths | Where the installer puts it |
|---|---|---|---|
| `config/ledger.example.toml` | annotated **dev example**, for running from a checkout | relative, resolved against the working directory | `/etc/promize/ledger.toml.example`, reference only |
| `config/ledger.service.toml` | **install template**, for the systemd service | absolute, matching every path this script creates | `/etc/promize/ledger.toml`, first install only |

Why the split matters: the unit runs with `WorkingDirectory=/opt/promize` (user
`promize`), so a relative path in the live file resolves under `/opt/promize`.
With the dev example installed as the live file, `approval.key_file =
"config/approval.key"` became `/opt/promize/config/approval.key` while the
installer creates `/etc/promize/approval.key`, so every gated write on a fresh
install was refused with `ApprovalDenied: approval key file not found:
/opt/promize/config/approval.key`, and `db_path`/`anchor.dir`/`backup.dir`
pointed at the read-only code tree. The installer therefore refuses to install a
template whose `store.db_path`, `approval.key_file`, `anchor.dir`,
`backup.dir` or `paths.migrations_dir` is not absolute, and prints the path it
rejects.

One manual edit is required after the first install. `[admin] principals` in
`/etc/promize/ledger.toml` ships as the placeholder
`prn_REPLACE_WITH_THE_OPERATOR_PRINCIPAL_ID`; replace it with the operator's
real `prn_...` id (find it with `ledger.admin_cli list-principals`, or `whoami`
on that principal's key). Until then the admin (rename) door refuses every
caller, fail closed. Check `[shared_scope] write_entities` against the fleet in
the same pass (the boundary compares the entity display name; the admin gate
compares the principal id). Both are deployment-owned values: edit them in
`/etc/promize/ledger.toml`, then `sudo ops/install.sh --restart-only`. The
installer prints this reminder when it creates the live file.

## Read receipt and read before acting (M7/M8, on by default)

A successful writer write (`open`, `transition`, `close`, `batch_verify`) is
refused with the typed `ReadReceiptRequired` unless the **same principal**
logged a successful `list_open` or `get` in the **same entity** within the
window. A read in another entity never authorises a write, and a coordinator
cannot write regardless.

```toml
[read_receipt]
enabled = true          # default; set false to switch the gate off
window_seconds = 900    # fifteen minutes
require_shared = true   # M8: also require a recent read of entity "all"

[shared_scope]
name = "all"                  # the neutral shared entity for fleet rules
write_entities = ["acme"]  # only these businesses' writers may write it
```

M8 adds a second rule: with `require_shared`, every write also needs a recent
successful `list_open`/`get` **against the shared entity** by the same
principal. A write in your own entity needs one read of each (own entity and
`all`); a write in `all` needs only the shared read, because both reduce to it.
That is "read before acting", enforced for ledger writes and nothing else: a
chat reply, a message or an email is not observable here, and a receipt proves a
read call happened, not that the model applied it.

Each check is one indexed lookup on the existing `call_log_entity_at_idx`
(no new table, no migration), runs before the store write, writes nothing itself
and touches no event or chain. A refusal is logged in `call_log` like any other,
against the **target** entity, so shared traffic is separable. Its cost, and the
one extra name lookup the shared-write boundary needs, are in
`ledger/access.py`.

Honest limits: it proves a read call happened, not that the model understood it,
and the receipt is a time window rather than a single-use token, so one read
covers every write inside the window. An agent that reads and then waits longer
than the window is refused and re-reads.

## The trial report (M7)

```sh
python3 -m ledger.ops_cli trial-report --config /etc/promize/ledger.toml \
  --dest /srv/promize/reports/trial-week-<date>.md \
  [--shadow shadow.tsv]
```

Read-only: the report opens the database with SQLite's `mode=ro`, never uses
`LedgerStore`, takes no writer lock and runs no migration, so it is safe while
the service is live. It prints one JSON object (path, bytes, chain result) and
exits 1 on failure. Metrics are reads before writes per routine run (plus per
principal per day as the robust fallback), refusals by reason including stale
writes, items per `(entity, status)`, transitions per day, recorded
`item.opened` per principal per entity with an optional shadow-list column, and
each entity's chain verification result. The optional `--shadow` file is
`PRINCIPAL<TAB>made`, one per line.

## Loopback and single writer

- The service binds `127.0.0.1:8787`; the unit also sets
  `IPAddressAllow=localhost` / `IPAddressDeny=any`.
- The store takes an exclusive advisory lock on
  `<db>.writer.lock` for its whole lifetime. A second **process** that opens the
  database in writer mode is refused with `WriterLocked` ("already open for
  write by another process"), not left to race SQLite. Several stores in one
  process share the lock. The lock file is forced to mode 0600 after the
  flock even if it pre-existed looser, and verified with `fstat`; a lock that
  cannot be tightened is refused. A lock path that is a symlink or not a
  regular file is refused without following or touching it, and the database
  writer path gets the same check before SQLite opens it. See
  `ledger/writerlock.py`, `ledger/db.py` and `tests/test_writerlock.py`.
- `/var/lib/promize/ledger.db` and its `-wal`/`-shm` sidecars are chmod 0600 on
  every connect (`ledger/db.py`).

## Backup and the restore drill

Nightly, by timer, via SQLite's online backup API (never a live file copy):

```sh
python3 -m ledger.ops_cli backup --config /etc/promize/ledger.toml
```

The restore drill restores the newest backup to a scratch path and requires
`verify_chain` and `verify_projection` to pass:

```sh
python3 -m ledger.ops_cli restore-drill --config /etc/promize/ledger.toml
```

Before a restart that can apply a migration, the installer proves the backup is
usable with a read-only check (integrity, ledger tables, same migration version,
a content match with the live ledger, and the chain re-verified); run it by hand
to inspect a file:

```sh
python3 -m ledger.ops_cli verify-backup --config /etc/promize/ledger.toml \
  --backup /var/backups/promize/ledger-<UTC>.db
```

Run it again after any schema or store change.

## Daily anchor (digest + timestamp only)

```sh
python3 -m ledger.ops_cli anchor --config /etc/promize/ledger.toml
```

One digest over every entity's chain head plus the UTC timestamp, appended to
`anchors.jsonl`. **No key, nothing sent.** Pushing the anchor off-box is left as
a deployment decision; set `[anchor] push_command` in
`/etc/promize/ledger.toml` to enable the manual push hook. Leave it empty for a
purely local anchor.

## MCP server

- Name: `promize-ai-ledger`
- Endpoint: `POST http://127.0.0.1:8787/mcp` (loopback only, no TLS)
- Tools: `open, transition, close, list_open, get, batch_verify, verify_chain,
  whoami, stats, list_items, list_entities, backup_status, approvals,
  trial_report, rename_entity`
- Auth: `Authorization: Bearer <key secret>`
- `stats` is **coordinator only**: aggregate reads, writes and refusals per hour
  or day over a window (default the last 24 hours), counts only. A writer or
  reader key is refused with a typed error and the refusal is logged.
- `scope` (M8) is accepted by `open, transition, close, list_open, get,
  batch_verify`; its only allowed value is `all`. `list_open`/`get` with
  `scope=all` read the shared fleet rules and log `entity='all'`; a shared write
  is refused with `AccessDenied` for any principal that is not a writer in
  `acme`, and the refusal is logged against `all`. Any other `scope` value
  fails closed with a typed error, logged against the caller. The schema's
  advertised `enum` is the configured `[shared_scope] name`; the access layer is
  the authority on which value is accepted.
- `owner` (the owner policy) must resolve to a live principal that holds a live
  writer or reader role in the item's entity: by principal id, or by a unique
  display name (case-insensitively). An unknown, ambiguous or foreign owner is
  refused with `OwnerNotMember`, and any writer of the entity may reassign to
  another member. `open` and `transition item.owner_set` enforce it.

### Shared fleet rules (`entity:all`)

A fourth entity, `all`, holds cross-cutting fleet rules: a credit-reporting rule
and whatever else the fleet needs everywhere. Every fleet principal (the writers
and the coordinator) reads it; only writers of `acme` write it, so no Alpha
or Beta content can enter through their keys. Its content must be
entity-neutral (no Alpha or Beta names, people or amounts), which is a rule
checked by inspection, not a filter the ledger runs. Workers hold no key and
cannot read or write it at all.

### Fleet rules seed

`python3 -m ledger.admin_cli seed-rules --config /etc/promize/ledger.toml \
--file <rules.tsv> --entity all` applies an operator-supplied, tab-separated
rules file into the shared entity, idempotently per `source`. `--file` is
required: the rules file is deployment data, not code, so nothing in this repo
is shipped as one and there is no default path to point at. Each row becomes
an `item.opened` under the fixed actor `promize-seed`. The seed writes off the
door, so the shared read receipt does not apply: it is an operator action, not a
decision agent. A malformed row fails closed; a missing file is skipped with a
note. The file is the recovery copy that lets a wipe stay a clean wipe.

### Provisioning keys (service stopped)

Key admin is local and is deliberately **not** on the MCP door. Because the
service owns the only write connection, stop it first:

```sh
sudo systemctl stop promize-ledger.service

# create the entities, the agent principals and their writer keys
cd /opt/promize
PYTHONPATH=/opt/promize python3 -m ledger.admin_cli create-entity \
  --config /etc/promize/ledger.toml --name "Business A" --actor operator
PYTHONPATH=/opt/promize python3 -m ledger.admin_cli create-principal \
  --config /etc/promize/ledger.toml --name "Agent A" --kind agent --actor operator
PYTHONPATH=/opt/promize python3 -m ledger.admin_cli grant-role \
  --config /etc/promize/ledger.toml --principal <prn> --entity <ent> \
  --role writer --actor operator
PYTHONPATH=/opt/promize python3 -m ledger.admin_cli mint-key \
  --config /etc/promize/ledger.toml --principal <prn> --entity <ent> \
  --role writer --actor operator    # prints the secret once

sudo systemctl start promize-ledger.service
```

Give each agent the secret for its own entity only. Each key secret is written
`0600` and is never echoed to stdout or the journal. A coordinator key is global
(no entity); writer/reader keys are scoped to the entity.

### Renaming an entity through the door (M9, admin only)

The one admin verb is `rename_entity {entity, name}`. It is metadata-only: only
`entities.name` changes, exactly one `entity.rename` row is written to
`admin_audit` with the caller's principal as actor, and no key is minted, no
item is written and no chain is touched; a no-op rename writes no audit row.
Deny is the default: the caller must hold the admin capability, either globally
through `[admin] principals` (principal **ids**, `prn_...`, v1's only grant) or
through the entity's own `entities.policy.admins` list (honoured by the gate,
but no command sets it yet). A legacy **name** entry is tolerated only when it
resolves to exactly one live principal; zero or several matches fail the gate
closed with a typed `AmbiguousAdminRef`, never picking one. A reader, writer or
coordinator key is refused with a typed `AccessDenied`, the refusal is logged
in `call_log` against the **target** entity, and nothing else is touched. The
web app uses a separate operator connection for it, so the viewer key stays
read-only.

```toml
[admin]
# principal IDS allowed to rename an entity
principals = ["prn_REPLACE_WITH_THE_OPERATOR_PRINCIPAL_ID"]
```

### Approval tokens for gated actions

```sh
python3 -m ledger.approval_cli keygen --key-file /etc/promize/approval.key  # install does this
python3 -m ledger.approval_cli issue --key-file /etc/promize/approval.key \
  --entity <ent> --item <itm> --type payment.authorised \
  --approver <prn-of-the-human-approver> --action '{"amount": 12400}'
```

The approver runs the CLI; the ledger only verifies and consumes the token.
