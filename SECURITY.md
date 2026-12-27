# Security Policy

## Supported versions

| Version | Supported |
| --- | --- |
| v1 (`main`) | yes |
| older tags | no |

## Reporting a vulnerability

Report privately through GitHub: open the repository's **Security** tab and
click **Report a vulnerability** (private security advisories). Do not open a
public issue for a security problem, and do not post exploit details in public.

Please include: the affected component and the commit; the impact; steps to
reproduce or a proof of concept; and any suggested fix.

We aim to acknowledge within 5 working days and to give an assessment and a fix
plan within 30 days. We will credit reporters who wish it, once a fix is released.

## Scope

Security-relevant surface:

- the engine's localhost MCP door (`/mcp`): authentication, entity scoping, the
  write path, the read receipt, approval tokens and the append-only chain;
- the read-only viewer and its JSON API (`/app`, `/api`), including loopback
  enforcement;
- the installer and systemd units, and key-file permissions;
- the clean-repo guard (`scripts/check_clean.py`) and the shipped bundle.

Not vulnerabilities, by design:

- the engine is loopback-only and must not be exposed to a network; putting a
  reverse proxy in front of it is the operator's responsibility;
- a local user who can already read the database file;
- the viewer has no sign-in: it is gated by the machine, not by a login.

## Hardening notes

- No secrets are committed. `scripts/check_clean.py` runs before the test suite
  and fails on key material or a banned term.
- Keys live outside the database, mode 0600; the approval key is separate.
- If you believe a key leaked, report it privately straight away.
