# @promize/ledger-viewer

The shared Promize ledger viewer: the pages' presentational body, the viewer
chrome, the UI primitives, the view models, the pure ledger shaping functions
and the brand tokens. It reads data through one small interface and never
imports Supabase, `server-only` or a Node builtin.

Two shells consume it:

- the **local viewer** in this package (`npm run build:local`): a static Next.js
  export served by the ledger engine at `/app`, reading same-origin `/api` JSON;
- **promize-cloud** (a separate repo), which pins this package at a tag and
  supplies the data through its server-only MCP client.

## Build the local bundle

```sh
npm ci
npm run build:local
```

`build:local` runs the static export, then `scripts/install-local-viewer.mjs`
copies `out/` to `../ledger/ui_dist/` (where `ledger/view.py` serves it) and
fails if the bundle carries any cloud-only or Node-only marker.

## Layout

| Path | What |
| --- | --- |
| `src/app/` | the local Next.js app shell (`layout.tsx`, the `/app` route, `globals.css`) |
| `src/viewer/` | the SPA router and the same-origin `/api` client |
| `src/components/viewer/views.tsx` | every page body, shared by both shells |
| `src/components/app/`, `src/components/ui/` | shared chrome and primitives |
| `src/lib/viewer/` | view models, capabilities and the cloud adapter boundary |
| `src/lib/ledger/` | shared ledger types and the pure reshaping functions |
| `design-tokens.ts` | the one source of the brand tokens (viewer, and cloud after Step B) |

The engine/bundle contract is `../docs/local-viewer-api.md`.
