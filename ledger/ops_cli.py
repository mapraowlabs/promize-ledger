"""Ops CLI: nightly backup, restore drill, backup verification, the daily
anchor stub and the M7 trial report.

    python -m ledger.ops_cli backup        --config /etc/promize/ledger.toml
    python -m ledger.ops_cli restore-drill --config /etc/promize/ledger.toml
    python -m ledger.ops_cli verify-backup --config /etc/promize/ledger.toml --backup <file>
    python -m ledger.ops_cli anchor        --config /etc/promize/ledger.toml
    python -m ledger.ops_cli trial-report  --config /etc/promize/ledger.toml --dest <file.md>

Prints one JSON object. Exit code 0 when the operation succeeded, 1 otherwise.
Everything here is local; the anchor push hook is off unless a command is
configured, and this CLI never sends, mails or posts on its own.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import ops, trial_report
from .config import Config


def _load_config(args) -> Config:
    base = Path(args.config).resolve().parent if args.config else None
    return Config.load(args.config, base=base)


def _emit(result: dict) -> int:
    print(json.dumps(result, sort_keys=True, indent=2, default=str))
    return 0 if result.get("ok") else 1


def _cmd_backup(args) -> int:
    config = _load_config(args)
    dest = Path(args.dest) if args.dest else (
        config.backup_dir / ops.backup_name()
    )
    return _emit(ops.backup_db(config.db_path, dest))


def _cmd_restore_drill(args) -> int:
    config = _load_config(args)
    backup = Path(args.backup) if args.backup else ops.latest_backup(config.backup_dir)
    if backup is None:
        return _emit(
            {
                "ok": False,
                "error": f"no backup found under {config.backup_dir}",
            }
        )
    scratch = (
        Path(args.scratch)
        if args.scratch
        else config.db_path.parent / "restore-drill" / "restored.db"
    )
    return _emit(
        ops.restore_drill(backup, scratch, migrations_dir=config.migrations_dir)
    )


def _cmd_verify_backup(args) -> int:
    config = _load_config(args)
    return _emit(ops.verify_backup(args.backup, config.db_path))


def _read_shadow(path: str | None) -> dict[str, int]:
    """Optional shadow list: PRINCIPAL<TAB>count, one per line.

    Operator's shadow list is how a made-promise count is compared with what the
    ledger recorded. It is never required: an agent with no entry is
    recorded-only, and the report says so.
    """
    if not path:
        return {}
    shadow: dict[str, int] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        # A principal name may contain a space, so the separator is the tab;
        # whitespace is accepted only when no tab is present.
        parts = line.split("\t")
        if len(parts) < 2:
            parts = line.split()
        if len(parts) < 2:
            continue
        try:
            shadow[parts[0]] = int(parts[1])
        except ValueError:
            raise SystemExit(f"shadow line is not PRINCIPAL<TAB>count: {line!r}")
    return shadow


def _cmd_trial_report(args) -> int:
    config = _load_config(args)
    shadow = _read_shadow(args.shadow)
    db = Path(args.db) if args.db else config.db_path
    return _emit(
        trial_report.write(db, args.dest, config=config, shadow=shadow)
    )


def _cmd_anchor(args) -> int:
    config = _load_config(args)
    push = None if args.no_push else config.anchor_push_command
    record = ops.run_anchor(
        config.db_path,
        config.anchor_dir,
        migrations_dir=config.migrations_dir,
        push_command=push,
    )
    result = dict(record)
    result["ok"] = True
    return _emit(result)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ledger.ops_cli",
        description=(
            "promize.ai ledger operations (backup, restore drill, anchor, trial report)"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    backup = sub.add_parser("backup", help="SQLite online backup of the ledger")
    backup.add_argument("--config", help="path to a ledger TOML config")
    backup.add_argument("--dest", help="destination .db path")
    backup.set_defaults(func=_cmd_backup)

    drill = sub.add_parser(
        "restore-drill", help="restore a backup to a scratch path and verify it"
    )
    drill.add_argument("--config", help="path to a ledger TOML config")
    drill.add_argument("--backup", help="backup file (default: newest in backup dir)")
    drill.add_argument("--scratch", help="scratch path to restore into")
    drill.set_defaults(func=_cmd_restore_drill)

    verify = sub.add_parser(
        "verify-backup",
        help="prove a backup is a real ledger database matching the live schema",
    )
    verify.add_argument("--config", help="path to a ledger TOML config")
    verify.add_argument("--backup", required=True, help="backup .db path to verify")
    verify.set_defaults(func=_cmd_verify_backup)

    report = sub.add_parser(
        "trial-report",
        help="read-only fleet trial report (Markdown) from call_log, items and chains",
    )
    report.add_argument("--config", help="path to a ledger TOML config")
    report.add_argument("--dest", required=True, help="Markdown file to write")
    report.add_argument("--db", help="database path (default: store.db_path)")
    report.add_argument(
        "--shadow",
        help="optional shadow list, one 'PRINCIPAL<TAB>made' per line",
    )
    report.set_defaults(func=_cmd_trial_report)

    anchor = sub.add_parser("anchor", help="write today's head digest + timestamp")
    anchor.add_argument("--config", help="path to a ledger TOML config")
    anchor.add_argument(
        "--no-push",
        action="store_true",
        help="write the anchor even if a push command is configured",
    )
    anchor.set_defaults(func=_cmd_anchor)

    return parser


def main(argv=None) -> int:
    args = _build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
