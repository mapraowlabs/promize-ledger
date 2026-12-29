# Contributing

Thanks for helping with the Commitment Ledger. This repository holds the engine
(Python 3, standard library only) and the shared viewer package (`viewer/`,
Next.js).

## Ground rules

- By contributing, you agree your work is licensed under `AGPL-3.0-only` (see
  [LICENSE](LICENSE)).
- Never commit secrets, real operator, entity, company, client or agent
  names, live data, databases, build output or evidence. The clean guard
  enforces this on every push and pull request.
- Be civil; see [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

## Develop

Requirements: Python 3.11 or newer (no third-party packages). Node 22 or newer,
only for the viewer.

```sh
git clone https://github.com/mapraowlabs/promize-ledger
cd promize-ledger
./run_tests.sh            # clean guard, then the unittest suite
```

The viewer:

```sh
cd viewer
npm ci
npm run build:local       # builds the local bundle into ../ledger/ui_dist
```

## The clean guard

`scripts/check_clean.py` scans the tree for key material and for private names.
The name gate ships in the repo as `scripts/private_names.sha256`: sha256 digests
of each normalised, lowercased private term, never plaintext. Because it is
committed, the gate runs on every push and in GitHub CI, and it **fails closed**
when that file is missing, empty or malformed. Matching is exact-token, not
substring, so ordinary English does not fail; `LICENSE` and
`CODE_OF_CONDUCT.md` are exempt from the name scan.

An external plaintext list is belt-and-braces: set `BANNED_TERMS` (comma
separated) or `BANNED_TERMS_FILE` (a path), or keep the gitignored repo-root
`.banned-terms`. Keep it outside the repo, because a plain tree copy would leak
it. With no external list the committed hashed gate still runs.

Use placeholders, never a real name. Prove the gate before relying on it: add a
private term to a scratch file and watch it exit 1, then delete the hashed list
and watch it refuse with a fail-closed message.

## Style

- Python: standard library only, type hints, tests under `tests/` with
  `unittest`.
- Keep the engine generic: no operator, company or client names in code, tests,
  docs or fixtures.
- Migrations are numbered and never edited once applied.
- Commits are small and focused, with a clear message.

## Pull requests

Say what changed, why, and how you tested it. Run `./run_tests.sh` (and the
viewer build, if you touched `viewer/`) before opening a PR.
