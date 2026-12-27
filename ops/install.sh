#!/usr/bin/env bash
# Install promize.ai / Commitment Ledger as a systemd service on this box.
#
#   sudo ops/install.sh                  install/update, then enable + restart
#   sudo ops/install.sh --restart-only   no file changes; daemon-reload + restart
#
# Creates the dedicated "promize" OS user, lays the code under /opt/promize
# (including the optional local viewer bundle at ledger/ui_dist/ when present),
# the config under /etc/promize, the state under /var/lib/promize and the
# backups under /var/backups/promize, then enables and restarts the service and
# enables the two timers (nightly backup, daily anchor). Before any restart that
# can apply a migration it takes and verifies an online backup of a live
# database and aborts if that backup fails; the readiness failure names that
# backup. Idempotent and safe to re-run: the service is restarted (never left on
# the old code) and the timers use `enable --now`.
#
# Changing host state requires root. If you are not root, this script prints
# the exact steps and stops; it does not try to work around the missing rights.
set -euo pipefail

MODE=install
case "${1:-}" in
  "") ;;
  --restart-only) MODE=restart-only ;;
  *) echo "usage: $0 [--restart-only]" >&2; exit 2 ;;
esac

REPO="$(cd "$(dirname "$0")/.." && pwd)"
PREFIX=/opt/promize
CONFDIR=/etc/promize
STATEDIR=/var/lib/promize
BACKUPDIR=/var/backups/promize
UNITS=/etc/systemd/system
SERVICE_USER=promize
PYTHON=/usr/bin/python3
# A pre-restart backup older than this is not trusted as fresh.
BACKUP_FRESH_MINUTES=5
BACKUP_TAKEN=""

if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
  cat >&2 <<EOF
ops/install.sh changes host state and must run as root. Run it as root:

  sudo $REPO/ops/install.sh

It will: create the "${SERVICE_USER}" system user; install code to $PREFIX,
config to $CONFDIR, state to $STATEDIR, backups to $BACKUPDIR; install and
enable promize-ledger.service plus the backup and anchor timers. Nothing is
sent off-box.
EOF
  exit 1
fi

[[ -x "$PYTHON" ]] || { echo "python3 not found at $PYTHON" >&2; exit 1; }

# Observation (b): the config is written in step 4, so read the host, port and
# server name from it here, at gate time, not before it exists.
read_server_config() {
  local cfg="$CONFDIR/ledger.toml" values
  values="$("$PYTHON" - "$cfg" <<'PY'
import sys, tomllib
from pathlib import Path
p = Path(sys.argv[1])
data = tomllib.loads(p.read_text()) if p.exists() else {}
server = data.get("server", {})
print(server.get("host", "127.0.0.1"), int(server.get("port", 8787)),
      server.get("name", "promize-ai-ledger"))
PY
)"
  read -r server_host server_port server_name <<<"$values"
}

# F16 + observation (a): the service must be active and answer a semantic MCP
# `initialize` with the expected name, not just have a listener on the port.
wait_for_ready() {
  bash "$REPO/ops/await_ready.sh" \
    "${server_host:-127.0.0.1}" "${server_port:-8787}" \
    "${server_name:-promize-ai-ledger}" "$PYTHON"
}

# The install template must carry the absolute systemd paths, the same ones this
# script creates. A relative path here is the F-install-parity bug: the unit's
# WorkingDirectory=$PREFIX turns it into $PREFIX/<path>, so the running service
# misses the approval key and state dir. Fail before touching the service.
check_install_template() {
  local template="$REPO/config/ledger.service.toml" bad
  [[ -f "$template" ]] || install_failed "missing install template $template"
  if ! bad="$("$PYTHON" - "$template" <<'PY'
import sys, tomllib
from pathlib import Path
p = Path(sys.argv[1])
try:
    data = tomllib.loads(p.read_text())
except Exception as exc:  # noqa: BLE001 - unparseable template fails the install
    print(f"unparseable: {exc}")
    raise SystemExit(0)
values = {
    "store.db_path": data.get("store", {}).get("db_path"),
    "approval.key_file": data.get("approval", {}).get("key_file"),
    "anchor.dir": data.get("anchor", {}).get("dir"),
    "backup.dir": data.get("backup", {}).get("dir"),
    "paths.migrations_dir": data.get("paths", {}).get("migrations_dir"),
}
bad = [f"{k}={v or '<missing>'}" for k, v in values.items()
       if not str(v or "").startswith("/")]
print("; ".join(bad))
PY
)"; then
    install_failed "cannot read the install template $template"
  fi
  if [[ -n "$bad" ]]; then
    install_failed "install template $template must use absolute paths (WorkingDirectory=$PREFIX); not absolute: $bad"
  fi
  echo "install template: config/ledger.service.toml (absolute paths verified)"
}

install_failed() {
  echo "ERROR: $1" >&2
  echo "--- journalctl -u promize-ledger.service -n 40 --no-pager ---" >&2
  journalctl -u promize-ledger.service -n 40 --no-pager >&2 || true
  echo "Resolved modes under $PREFIX:" >&2
  find "$PREFIX" -maxdepth 3 -printf '%M %u:%g %p\n' >&2 || true
  exit 1
}

# The local viewer is a prebuilt static bundle (the viewer package's
# `build:local` output) at ledger/ui_dist/. It is gitignored, so a clean clone or a packaged
# release may have none, and the engine still installs: the ledger must never
# depend on the UI. But a release that ships no viewer should say so loudly,
# not install silently. Either way this returns 0 and the install continues.
viewer_bundle_shell() {
  local dir="$REPO/ledger/ui_dist" candidate
  for candidate in app/index.html app.html index.html; do
    if [[ -f "$dir/$candidate" ]]; then
      printf '%s\n' "$dir/$candidate"
      return 0
    fi
  done
  return 1
}

check_viewer_bundle() {
  local shell
  if shell="$(viewer_bundle_shell)"; then
    echo "viewer bundle: found ($shell)"
    return 0
  fi
  cat >&2 <<EOF
WARNING: no local viewer bundle at $REPO/ledger/ui_dist/, so this install
carries the engine and /mcp but not the /app viewer. That is a valid install:
the ledger never depends on the UI. To include the viewer, build it from the
viewer/ package in this repository with

  cd viewer && npm ci && npm run build:local

which installs the bundle into ledger/ui_dist/ with no separate copy step, then
run this installer. See ops/README.md for the install and release details.
Without the bundle, /app answers the "viewer assets are not installed" page,
which points back here.
EOF
  return 0
}

# The live database path and the backup directory, from the live config. If the
# config does not exist yet there is no ledger to protect (a first install), so
# both are empty. The config, not a constant, is the source of truth because the
# backup unit and the service read the same file.
read_backup_paths() {
  "$PYTHON" - "$CONFDIR/ledger.toml" <<'PY'
import sys, tomllib
from pathlib import Path
p = Path(sys.argv[1])
if not p.exists():
    print("\n")
    raise SystemExit(0)
data = tomllib.loads(p.read_text())
print(data.get("store", {}).get("db_path", "/var/lib/promize/ledger.db"))
print(data.get("backup", {}).get("dir", "/var/backups/promize"))
PY
}

# M6 backup gate. A schema migration applies when the service restarts onto new
# code, so a live database must have a verified backup first: the same online
# SQLite backup the nightly unit runs (`systemctl start
# promize-ledger-backup.service`), never a copy of a live WAL file. The accepted
# file must be NEW to this run (name absent before the unit started, mtime at or
# after it) and must pass `ledger.ops_cli verify-backup` (integrity_check ok, a
# ledger database at the live migration version). Any failure aborts before the
# service is restarted and prints the backup unit's journal. A readiness failure
# after the restart names this file.
backup_gate() {
  local paths db_path backup_dir before_names started_epoch newest
  mapfile -t paths < <(read_backup_paths)
  db_path="${paths[0]:-}"
  backup_dir="${paths[1]:-}"
  if [[ -z "$db_path" ]]; then
    echo "backup gate: no live ledger config yet; nothing to protect"
    return 0
  fi
  if [[ ! -f "$db_path" ]]; then
    echo "backup gate: no ledger database at $db_path yet; nothing to protect"
    return 0
  fi
  echo "backup gate: online backup of $db_path before the restart (a migration may apply)"
  # Record what already exists and when this run starts, before the unit runs,
  # so a planted or touched file cannot be mistaken for this run's backup (F27).
  if ! before_names="$(find "$backup_dir" -maxdepth 1 -type f -name 'ledger-*.db' \
        -printf '%f\n' 2>/dev/null | sort)"; then
    backup_gate_failed "cannot list the backup directory $backup_dir"
  fi
  started_epoch="$(date +%s)"
  if ! systemctl start promize-ledger-backup.service; then
    backup_gate_failed "the pre-migration backup unit failed"
  fi
  # Do not trust the exit code. Accept only the newest fresh, non-empty file that
  # is new to this run; anything already present is disqualified even if fresh.
  local candidates line candidate name mtime
  if ! candidates="$(find "$backup_dir" -maxdepth 1 -type f -name 'ledger-*.db' \
        -mmin "-$BACKUP_FRESH_MINUTES" -size +0c -printf '%T@ %p\n' 2>/dev/null \
        | sort -rn)"; then
    backup_gate_failed "cannot list the backup directory $backup_dir"
  fi
  newest=""
  while IFS= read -r line; do
    [[ -z "$line" ]] && continue
    candidate="${line#* }"
    name="$(basename "$candidate")"
    if printf '%s\n' "$before_names" | grep -Fxq "$name"; then
      echo "backup gate: ignoring $name: it existed before this run" >&2
      continue
    fi
    mtime="$(stat -c %Y "$candidate" 2>/dev/null || echo 0)"
    if [[ "$mtime" -lt "$started_epoch" ]]; then
      echo "backup gate: ignoring $name: older than this run" >&2
      continue
    fi
    # Reject a shared inode (F33), mirroring the F22 check in db.py: a hardlink
    # is a regular file, new to the run and content-identical, but the restore
    # source would be the same inode as the database it protects. A multiply
    # linked file is never an independent backup.
    local nlink live_dev_ino cand_dev_ino
    nlink="$(stat -c %h "$candidate" 2>/dev/null || echo 1)"
    if [[ "$nlink" -gt 1 ]]; then
      backup_gate_failed "candidate $candidate has $nlink hard links; a shared inode is not an independent backup"
    fi
    live_dev_ino="$(stat -c '%d:%i' "$db_path" 2>/dev/null || true)"
    cand_dev_ino="$(stat -c '%d:%i' "$candidate" 2>/dev/null || true)"
    if [[ -n "$cand_dev_ino" && "$cand_dev_ino" == "$live_dev_ino" ]]; then
      backup_gate_failed "candidate $candidate is the same file (device:inode) as the live database $db_path"
    fi
    newest="$candidate"
    break
  done <<<"$candidates"
  if [[ -z "$newest" || ! -s "$newest" ]]; then
    backup_gate_failed "no backup new to this run was written under $backup_dir"
  fi
  BACKUP_TAKEN="$newest"
  echo "backup gate: new file $(stat -c '%s' "$newest") bytes at $BACKUP_TAKEN"
  # Validate the contents, not just the stat: integrity_check and the live
  # schema version, read-only, so a planted or corrupt file fails (F27).
  local verify_out
  if ! verify_out="$(PYTHONPATH="$PREFIX" "$PYTHON" -m ledger.ops_cli verify-backup \
        --config "$CONFDIR/ledger.toml" --backup "$newest" 2>&1)"; then
    echo "$verify_out" >&2
    backup_gate_failed "backup $newest did not verify as a current ledger database"
  fi
  echo "backup gate: verified $BACKUP_TAKEN"
}

backup_gate_failed() {
  echo "ERROR: $1; the service was NOT restarted" >&2
  echo "--- journalctl -u promize-ledger-backup.service -n 40 --no-pager ---" >&2
  journalctl -u promize-ledger-backup.service -n 40 --no-pager >&2 || true
  exit 1
}

# The service is enabled then restarted, so a re-run picks up new code. The
# timers are idempotent; `enable --now` on them is harmless on a re-run.
enable_and_start_service() {
  read_server_config
  systemctl daemon-reload
  systemctl enable promize-ledger.service
  # F16 pre-start gate: import as the service user before the restart, so a
  # permission or packaging error is caught before systemd sees it.
  if ! runuser -u "$SERVICE_USER" -- env PYTHONPATH="$PREFIX" "$PYTHON" -c \
       'import ledger, ledger.server, ledger.__main__'; then
    install_failed "the $SERVICE_USER user cannot import the ledger package under $PREFIX"
  fi
  # M6: protect a live database before the restart can apply a migration.
  backup_gate
  systemctl restart promize-ledger.service
  systemctl enable --now promize-ledger-backup.timer
  systemctl enable --now promize-ledger-anchor.timer
  # F16 readiness gate: active and listening, or the install failed. If a
  # migration has just run, name the pre-migration backup, which is the restore
  # source; the installer never restores on its own.
  if ! wait_for_ready; then
    install_failed "promize-ledger.service is not active and listening on 127.0.0.1:$server_port; pre-migration backup: ${BACKUP_TAKEN:-none taken (no live database)}"
  fi
}

report_units() {
  echo "Unit state:"
  for unit in promize-ledger.service promize-ledger-backup.timer promize-ledger-anchor.timer; do
    printf '  %-36s active=%s enabled=%s\n' "$unit" \
      "$(systemctl is-active "$unit" 2>/dev/null || true)" \
      "$(systemctl is-enabled "$unit" 2>/dev/null || true)"
  done
}

if [[ "$MODE" == "restart-only" ]]; then
  echo "restart-only: not touching the user, files or units"
  enable_and_start_service
  report_units
  exit 0
fi

# 1. dedicated OS user
if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
  useradd --system --home-dir "$STATEDIR" --shell /usr/sbin/nologin "$SERVICE_USER"
  echo "created system user $SERVICE_USER"
fi

# 2. directories
install -d -o "$SERVICE_USER" -g "$SERVICE_USER" -m 0700 "$STATEDIR" "$STATEDIR/anchors"
install -d -o "$SERVICE_USER" -g "$SERVICE_USER" -m 0700 "$BACKUPDIR"
install -d -o root -g root -m 0755 "$PREFIX" "$CONFDIR"

# 3. code (read-only for the service user). The viewer bundle is optional and
# separate from the ledger; say clearly whether this install carries it. A
# clean clone or a packaged release may not, and the ledger installs either way.
check_viewer_bundle
rm -rf "$PREFIX/ledger" "$PREFIX/migrations"
cp -a "$REPO/ledger" "$PREFIX/ledger"
cp -a "$REPO/migrations" "$PREFIX/migrations"
cp -a "$REPO/README.md" "$PREFIX/README.md"
chown -R root:root "$PREFIX"
# F16: do not inherit the private workspace's modes; set them explicitly.
bash "$REPO/ops/set_tree_modes.sh" "$PREFIX"
chmod -R a-w "$PREFIX"

# 4. config: two files ship, and only one of them is an install template.
#   config/ledger.example.toml   annotated DEV example, relative paths, used
#                                from a checkout; installed only as .example
#   config/ledger.service.toml   INSTALL TEMPLATE, absolute paths that match
#                                everything this script creates, installed as
#                                /etc/promize/ledger.toml on a first install
# The template is not cosmetic: with the dev-relative paths the service resolves
# them under WorkingDirectory=$PREFIX, so the ledger looked for the approval key
# at $PREFIX/config/approval.key instead of $CONFDIR/approval.key and refused
# every gated write (ApprovalDenied). Never clobber a live file.
check_install_template
install -m 0640 -o root -g "$SERVICE_USER" \
  "$REPO/config/ledger.example.toml" "$CONFDIR/ledger.toml.example"
if [[ ! -f "$CONFDIR/ledger.toml" ]]; then
  install -m 0640 -o root -g "$SERVICE_USER" \
    "$REPO/config/ledger.service.toml" "$CONFDIR/ledger.toml"
  echo "created $CONFDIR/ledger.toml from config/ledger.service.toml"
  cat <<EOF
MANUAL STEP before gated writes: edit $CONFDIR/ledger.toml
  * [admin] principals: replace prn_REPLACE_WITH_THE_OPERATOR_PRINCIPAL_ID with
    the operator's real prn_... id. Until then the rename door denies everyone.
  * [shared_scope] write_entities: check it against the fleet.
Then: sudo systemctl restart promize-ledger.service
EOF
fi

# 5. approval key (0600, owned by the service user), only if absent
if [[ ! -f "$CONFDIR/approval.key" ]]; then
  "$PYTHON" -m ledger.approval_cli keygen --key-file "$CONFDIR/approval.key" \
    2>/dev/null || PYTHONPATH="$PREFIX" "$PYTHON" -m ledger.approval_cli \
      keygen --key-file "$CONFDIR/approval.key"
fi
chown "$SERVICE_USER:$SERVICE_USER" "$CONFDIR/approval.key"
chmod 0600 "$CONFDIR/approval.key"

# 6. units and timers
for unit in promize-ledger.service \
            promize-ledger-backup.service promize-ledger-backup.timer \
            promize-ledger-anchor.service promize-ledger-anchor.timer; do
  install -m 0644 "$REPO/ops/$unit" "$UNITS/$unit"
done

enable_and_start_service
report_units

echo "Installed and restarted; service active on 127.0.0.1:$server_port."
echo "Status: systemctl status promize-ledger.service"
echo "Logs:               journalctl -u promize-ledger.service -f"
echo "MCP endpoint:       http://127.0.0.1:8787/mcp"
