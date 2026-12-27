"""Approver CLI: mint the key file and issue approval tokens.

    python -m ledger.approval_cli keygen --key-file config/approval.key
    python -m ledger.approval_cli issue --key-file config/approval.key \\
        --entity ent_x --item itm_y --type payment.authorised \\
        --approver prn_boss --action '{"amount": 12400}'

The issuer is local and the approver runs it; the ledger never issues tokens,
it only verifies and consumes them.
"""

from __future__ import annotations

import argparse
import json
import sys

from . import approval


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ledger.approval_cli",
        description="promize.ai approval-token issuer (local, HMAC-SHA256)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    keygen = sub.add_parser("keygen", help="create a 0600 approval key file")
    keygen.add_argument("--key-file", required=True)
    keygen.add_argument("--force", action="store_true", help="overwrite an existing file")

    issue = sub.add_parser("issue", help="issue one approval token")
    issue.add_argument("--key-file", required=True)
    issue.add_argument("--entity", required=True)
    issue.add_argument("--item", required=True)
    issue.add_argument("--type", required=True, dest="type")
    issue.add_argument("--approver", required=True, help="principal id of the approver")
    issue.add_argument(
        "--action", default="{}", help="JSON action descriptor (amount, recipient, ...)"
    )
    issue.add_argument(
        "--ttl",
        type=float,
        default=approval.DEFAULT_TTL_SECONDS,
        help="seconds until the token expires",
    )
    issue.add_argument("--json", action="store_true", help="print the full JSON result")
    return parser


def main(argv=None) -> int:
    args = _build_parser().parse_args(argv)

    if args.command == "keygen":
        key = approval.generate_key()
        approval.save_key(args.key_file, key, force=args.force)
        print(f"wrote 0600 approval key to {args.key_file}")
        return 0

    try:
        action = json.loads(args.action)
    except json.JSONDecodeError as exc:
        print(f"action is not valid JSON: {exc}", file=sys.stderr)
        return 2

    key = approval.load_key(args.key_file)
    issued = approval.issue_token(
        key,
        entity=args.entity,
        item=args.item,
        type=args.type,
        approver=args.approver,
        action=action,
        ttl_seconds=args.ttl,
    )
    if args.json:
        print(json.dumps(issued))
    else:
        print(issued["token"])
        print(f"# action_digest {issued['payload']['action_digest']}", file=sys.stderr)
        print(f"# expires_at {issued['payload']['expires_at']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
