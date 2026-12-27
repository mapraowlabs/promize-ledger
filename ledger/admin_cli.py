"""Local-only admin CLI: entities, principals, roles and keys.

    python -m ledger.admin_cli create-entity    --name "Acme" --actor operator
    python -m ledger.admin_cli rename-entity    --entity example --name acme --actor operator
    python -m ledger.admin_cli create-principal --name "Agent A" --kind agent --actor operator
    python -m ledger.admin_cli grant-role --principal prn_x --entity ent_y --role writer --actor operator
    python -m ledger.admin_cli mint-key  --principal prn_x --entity ent_y --role writer --actor operator
    python -m ledger.admin_cli rotate-key --key-id key_z --actor operator
    python -m ledger.admin_cli revoke-key --key-id key_z --actor operator
    python -m ledger.admin_cli list-keys
    python -m ledger.admin_cli seed-rules --file /etc/promize/fleet-rules.tsv

This is deliberately not on the MCP door. It is a second writer, so it refuses
to run while the service holds the single-writer lock; stop the service, run it,
then start the service. A minted key's secret is printed once and never stored.

`seed-rules` is the M8 fleet-rules seed: it writes the lines of an
operator-supplied TSV (`--file`, required: the rules file is deployment data and
is not shipped with the code) as `item.opened` events in the shared entity `all`
under the fixed actor ``promize-seed``, idempotently per ``source``. It writes
of the door, so the shared read receipt does not apply: this is an operator
action, not a decision agent, and the chain still audits it.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import seed as _seed
from .access import AccessLayer
from .config import Config
from .errors import LedgerError
from .store import LedgerStore


def _open_store(args) -> LedgerStore:
    base = Path(args.config).resolve().parent if args.config else None
    config = Config.load(args.config, base=base)
    try:
        return LedgerStore.open(config.db_path, config=config)
    except LedgerError as exc:
        print(
            "cannot open the ledger for write: "
            f"{exc}\nStop the service first, for example:\n"
            "  sudo systemctl stop promize-ledger.service\n"
            "... run this command ...\n"
            "  sudo systemctl start promize-ledger.service",
            file=sys.stderr,
        )
        raise SystemExit(2)


def _emit(result) -> int:
    print(json.dumps(result, sort_keys=True, indent=2, default=str))
    return 0


def _cmd_create_entity(args) -> int:
    store = _open_store(args)
    try:
        entity = store.create_entity(
            args.name, actor=args.actor, entity_id=getattr(args, "id", None)
        )
    finally:
        store.close()
    return _emit({"ok": True, "entity": entity})


def _cmd_rename_entity(args) -> int:
    store = _open_store(args)
    try:
        result = store.rename_entity(args.entity, args.name, actor=args.actor)
    finally:
        store.close()
    return _emit({"ok": True, **result})


def _cmd_create_principal(args) -> int:
    store = _open_store(args)
    try:
        principal = store.create_principal(args.name, args.kind, actor=args.actor)
    finally:
        store.close()
    return _emit({"ok": True, "principal": principal})


def _cmd_grant_role(args) -> int:
    store = _open_store(args)
    access = AccessLayer(store)
    try:
        access.grant_role(args.principal, args.entity, args.role, actor=args.actor)
    finally:
        store.close()
    return _emit({"ok": True})


def _cmd_mint_key(args) -> int:
    store = _open_store(args)
    access = AccessLayer(store)
    try:
        key_id, secret = access.mint_key(
            args.principal,
            args.entity,
            args.role,
            actor=args.actor,
            ttl_seconds=args.ttl,
        )
    finally:
        store.close()
    return _emit(
        {
            "ok": True,
            "key_id": key_id,
            "role": args.role,
            "entity": args.entity,
            "principal": args.principal,
            "secret": secret,
            "note": "store this secret now; it is shown once and never again",
        }
    )


def _cmd_rotate_key(args) -> int:
    store = _open_store(args)
    access = AccessLayer(store)
    try:
        key_id, secret = access.rotate_key(
            args.key_id, actor=args.actor, grace_seconds=args.grace
        )
    finally:
        store.close()
    return _emit({"ok": True, "key_id": key_id, "secret": secret})


def _cmd_revoke_key(args) -> int:
    store = _open_store(args)
    access = AccessLayer(store)
    try:
        access.revoke_key(args.key_id, actor=args.actor, reason=args.reason)
    finally:
        store.close()
    return _emit({"ok": True, "key_id": args.key_id, "revoked": True})


def _cmd_seed_rules(args) -> int:
    """Apply the operator's TSV rules file into the shared entity, idempotently."""
    try:
        rows = _seed.load(args.file)
    except _seed.InvalidEvent as exc:
        print(f"malformed seed: {exc}", file=sys.stderr)
        _emit({"ok": False, "error": f"malformed seed: {exc}"})
        return 1
    except OSError as exc:
        print(f"cannot read seed {args.file}: {exc}", file=sys.stderr)
        _emit({"ok": False, "error": f"cannot read seed: {exc}"})
        return 1
    if rows is None:
        note = f"no seed file at {args.file}; skipping the fleet-rules seed"
        print(note, file=sys.stderr)
        return _emit({"ok": True, "skipped": note, "file": args.file, "rows": 0})
    store = _open_store(args)
    try:
        result = _seed.apply(
            store, rows, entity=args.entity, actor=args.actor or _seed.SEED_ACTOR
        )
    finally:
        store.close()
    result["file"] = args.file
    return _emit(result)


def _cmd_list_entities(args) -> int:
    store = _open_store(args)
    try:
        entities = store.list_entities_detail()
    finally:
        store.close()
    return _emit({"ok": True, "entities": entities})


def _cmd_list_principals(args) -> int:
    store = _open_store(args)
    try:
        principals = store.list_principals()
    finally:
        store.close()
    return _emit({"ok": True, "principals": principals})


def _cmd_list_keys(args) -> int:
    store = _open_store(args)
    access = AccessLayer(store)
    try:
        keys = access.list_keys(args.principal)
    finally:
        store.close()
    return _emit({"ok": True, "keys": keys})


def _add_common(parser) -> None:
    parser.add_argument("--config", help="path to a ledger TOML config")
    parser.add_argument("--actor", required=True, help="admin principal id for the audit")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ledger.admin_cli",
        description="promize.ai local admin (entities, principals, roles, keys)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    ce = sub.add_parser("create-entity", help="create an entity")
    _add_common(ce)
    ce.add_argument("--name", required=True)
    ce.add_argument(
        "--id",
        help=(
            "reserved entity id (used for the M8 shared entity, whose id is "
            "'all' so call_log and events agree with the scope name)"
        ),
    )
    ce.set_defaults(func=_cmd_create_entity)

    re_ = sub.add_parser(
        "rename-entity",
        help="rename an entity's display name (metadata only, audited)",
    )
    _add_common(re_)
    re_.add_argument("--entity", required=True, help="entity id or current name")
    re_.add_argument("--name", required=True, help="new display name")
    re_.set_defaults(func=_cmd_rename_entity)

    cp = sub.add_parser("create-principal", help="create a principal")
    _add_common(cp)
    cp.add_argument("--name", required=True)
    cp.add_argument("--kind", required=True, choices=["agent", "human"])
    cp.set_defaults(func=_cmd_create_principal)

    gr = sub.add_parser("grant-role", help="grant a principal a role in an entity")
    _add_common(gr)
    gr.add_argument("--principal", required=True)
    gr.add_argument("--entity", help="omit for the global coordinator role")
    gr.add_argument("--role", required=True, choices=["writer", "reader", "coordinator"])
    gr.set_defaults(func=_cmd_grant_role)

    mk = sub.add_parser("mint-key", help="mint a key; the secret is shown once")
    _add_common(mk)
    mk.add_argument("--principal", required=True)
    mk.add_argument("--entity", help="omit for the global coordinator key")
    mk.add_argument("--role", required=True, choices=["writer", "reader", "coordinator"])
    mk.add_argument("--ttl", type=float, help="seconds until the key expires")
    mk.set_defaults(func=_cmd_mint_key)

    rk = sub.add_parser("rotate-key", help="rotate a key with a grace window")
    _add_common(rk)
    rk.add_argument("--key-id", required=True)
    rk.add_argument("--grace", type=float, default=86400)
    rk.set_defaults(func=_cmd_rotate_key)

    vk = sub.add_parser("revoke-key", help="revoke a key at once")
    _add_common(vk)
    vk.add_argument("--key-id", required=True)
    vk.add_argument("--reason")
    vk.set_defaults(func=_cmd_revoke_key)

    le = sub.add_parser("list-entities", help="list entities (metadata only)")
    le.add_argument("--config", help="path to a ledger TOML config")
    le.set_defaults(func=_cmd_list_entities)

    lp = sub.add_parser("list-principals", help="list principals (metadata only)")
    lp.add_argument("--config", help="path to a ledger TOML config")
    lp.set_defaults(func=_cmd_list_principals)

    sr = sub.add_parser(
        "seed-rules",
        help="apply a TSV rules file into the shared entity (idempotent)",
    )
    sr.add_argument("--config", help="path to a ledger TOML config")
    # No default path: the rules file is operator data and is never shipped, so
    # a guessed default would only point at a file that does not exist.
    sr.add_argument(
        "--file",
        required=True,
        help="seed file to apply (required), e.g. /etc/promize/fleet-rules.tsv",
    )
    sr.add_argument("--entity", default="all", help="target entity (default: all)")
    sr.add_argument(
        "--actor",
        default=_seed.SEED_ACTOR,
        help=f"audit actor for the seeded events (default: {_seed.SEED_ACTOR})",
    )
    sr.set_defaults(func=_cmd_seed_rules)

    lk = sub.add_parser("list-keys", help="list key metadata (never secrets)")
    lk.add_argument("--config", help="path to a ledger TOML config")
    lk.add_argument("--principal")
    lk.set_defaults(func=_cmd_list_keys)

    return parser


def main(argv=None) -> int:
    args = _build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
