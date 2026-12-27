# Contributing

Thanks for helping with the Commitment Ledger. This repository holds the engine
(Python 3, standard library only) and the shared viewer package (`viewer/`,
Next.js).

## Ground rules

- By contributing, you agree your work is licensed under `AGPL-3.0-only` (see
  [LICENSE](LICENSE)).
- Never commit secrets, real operator, company or client names, live data,
  databases, build output or evidence. The clean guard exists to catch this.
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

`scripts/check_clean.py` scans the tree for key material and for the terms in a
banned list. The real list lives outside the repository: set `BANNED_TERMS`
(comma separated) or `BANNED_TERMS_FILE` (a path). With no list it still runs the
key checks and only warns. Test it in both directions before relying on it: a
dummy key or name must make it exit 1.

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
