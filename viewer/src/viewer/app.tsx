"use client";

import { useEffect, useState } from "react";

import {
  ApprovalsView,
  ChainView,
  EntitiesView,
  ItemDetailView,
  ItemsView,
  OverviewView,
  SettingsView,
} from "@/components/viewer/views";
import { PageHeader } from "@/components/app/page-header";
import { EmptyState } from "@/components/app/states";
import { ThemeToggle } from "@/components/app/theme-toggle";
import {
  isActivePath,
  navItemClass,
  VIEWER_NAV,
} from "@/components/app/viewer-nav";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import type { VerifyChainResult } from "@/lib/ledger/types";
import type { LocalInstallInfo } from "@/lib/viewer/models";
import { LOCAL_CAPABILITIES } from "@/lib/viewer/types";
import {
  getApprovals,
  getChain,
  getEntities,
  getItem,
  getItems,
  getMeta,
} from "./api";
import { useInternalLinks, usePathname } from "./router";

type Async<T> =
  | { status: "loading" }
  | { status: "ok"; data: T }
  | { status: "error"; error: string };

function useAsync<T>(load: () => Promise<T>, key: string): Async<T> {
  const [state, setState] = useState<Async<T>>({ status: "loading" });
  useEffect(() => {
    let alive = true;
    setState({ status: "loading" });
    load()
      .then((data) => {
        if (alive) setState({ status: "ok", data });
      })
      .catch((err: unknown) => {
        if (alive) {
          setState({
            status: "error",
            error: err instanceof Error ? err.message : "could not read the ledger",
          });
        }
      });
    return () => {
      alive = false;
    };
    // `key` captures every input the loader reads.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return state;
}

export default function LocalApp() {
  useInternalLinks();
  const path = usePathname();
  const meta = useAsync<LocalInstallInfo>(getMeta, "meta");

  // The engine 302s `/` to `/app/`; if the bundle is opened at `/` directly,
  // replace the history entry so the address bar and the router agree.
  useEffect(() => {
    if (path === "/") {
      window.history.replaceState(null, "", "/app/");
      window.dispatchEvent(new Event("promize:navigate"));
    }
  }, [path]);

  if (meta.status === "error") {
    return <FatalState error={meta.error} />;
  }

  const active = normalize(path);
  const install = meta.status === "ok" ? meta.data : null;
  const installPending = meta.status === "loading";

  return (
    <div className="viewer-shell flex min-h-screen flex-col bg-background text-foreground md:flex-row">
      <LocalShell path={active} install={install} />
      <div className="flex min-w-0 flex-1 flex-col">
        <div role="status" className="notice">
          <div className="viewer-content py-2 text-xs font-semibold">
            Local viewer · no sign-in · anyone who can reach this port can read
            the ledger
          </div>
        </div>
        <main className="min-w-0 flex-1">
          <div className="viewer-content py-6 sm:py-8">
            <Route
              path={active}
              install={install}
              installPending={installPending}
            />
          </div>
        </main>
      </div>
    </div>
  );
}

/** Strip trailing slashes (except root) so `trailingSlash` URLs compare equal. */
function normalize(path: string): string {
  if (path.length > 1 && path.endsWith("/")) return path.replace(/\/+$/, "");
  return path;
}

function LocalShell({
  path,
  install,
}: {
  path: string;
  install: LocalInstallInfo | null;
}) {
  return (
    <aside className="flex w-full shrink-0 flex-col border-b border-line bg-bg-soft md:sticky md:top-0 md:h-screen md:w-[var(--rail-w)] md:border-b-0 md:border-r">
      <div className="rail-pad flex items-center justify-between gap-3 border-b border-line py-3 md:py-4">
        <a
          href="/app/"
          aria-label="Promize local viewer"
          className="inline-flex items-center"
        >
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img
            src="/brand/promize-lockup-horizontal.svg"
            alt="Promize"
            width={120}
            height={25}
          />
        </a>
        <div className="md:hidden">
          <ThemeToggle />
        </div>
      </div>

      <div className="rail-pad hidden border-b border-line py-4 md:block">
        <p className="eyebrow">Connection</p>
        <p className="mt-2 text-sm font-semibold">Local ledger</p>
        <p className="font-mono text-xs text-ink-muted">
          {install?.readOnly ? "read-only" : "unknown"} ·{" "}
          {install?.scope ?? "all entities"}
        </p>
      </div>

      <nav
        className="rail-pad flex gap-1 overflow-x-auto py-2 md:flex-1 md:flex-col md:gap-0.5 md:overflow-y-auto md:py-3"
        aria-label="App"
      >
        {VIEWER_NAV.map((item) => (
          <a
            key={item.href}
            href={item.href}
            className={navItemClass(isActivePath(item.href, path))}
          >
            {item.label}
          </a>
        ))}
      </nav>

      <div className="rail-pad hidden border-t border-line py-4 md:block">
        <ThemeToggle className="mb-4" />
        <div className="text-xs text-ink-muted">
          <p className="truncate">Local viewer</p>
          <p className="mt-1 truncate font-mono">
            API v{install?.apiVersion ?? "?"}
            {install?.engineVersion ? ` · engine ${install.engineVersion}` : ""}
          </p>
          <p className="mt-2">Read-only</p>
        </div>
      </div>
    </aside>
  );
}

function Route({
  path,
  install,
  installPending,
}: {
  path: string;
  install: LocalInstallInfo | null;
  installPending: boolean;
}) {
  if (path === "/app") return <OverviewPage />;
  if (path === "/app/items") return <ItemsPage />;
  if (path.startsWith("/app/items/"))
    return <ItemPage id={decodeURIComponent(path.slice("/app/items/".length))} />;
  if (path === "/app/entities") return <EntitiesPage />;
  if (path === "/app/chain") return <ChainPage />;
  if (path === "/app/backups") return <BackupsPage />;
  if (path === "/app/approvals") return <ApprovalsPage />;
  if (path === "/app/trial-report") return <TrialReportPage />;
  if (path === "/app/settings")
    return <SettingsPage install={install} installPending={installPending} />;
  return (
    <>
      <PageHeader title="Not found" />
      <EmptyState
        title="No such page"
        body={`There is no viewer route at ${path}.`}
        action={{ href: "/app/", label: "Back to overview" }}
      />
    </>
  );
}

function OverviewPage() {
  const state = useAsync(async () => {
    const [meta, items, chain] = await Promise.all([
      getMeta(),
      getItems({ status: "open", limit: 5 }),
      getChain(),
    ]);
    return { meta, items, chain };
  }, "overview");
  if (state.status === "loading") return <Loading />;
  if (state.status === "error") return <ErrorState error={state.error} />;
  const { meta, items, chain } = state.data;
  return (
    <OverviewView
      connectionLabel="Local ledger"
      role={meta.scope}
      openCount={meta.counts.open}
      more={items.truncated}
      openItems={items.rows}
      who={{
        key_id: "local",
        principal: "Local viewer",
        entity: null,
        role: "coordinator",
      }}
      chain={chain}
    />
  );
}

function ItemsPage() {
  const state = useAsync(() => getItems({ status: "open", limit: 100 }), "items");
  if (state.status === "loading") return <Loading />;
  if (state.status === "error") return <ErrorState error={state.error} />;
  return (
    <ItemsView
      rows={state.data.rows}
      nextCursor={state.data.nextCursor}
      status="open"
    />
  );
}

function ItemPage({ id }: { id: string }) {
  const state = useAsync(() => getItem(id, { eventsLimit: 100 }), `item:${id}`);
  if (state.status === "loading") return <Loading />;
  if (state.status === "error") return <ErrorState error={state.error} />;
  return (
    <ItemDetailView
      itemId={id}
      item={state.data.item}
      events={state.data.events}
      notFound={!state.data.item}
    />
  );
}

function EntitiesPage() {
  const state = useAsync(getEntities, "entities");
  if (state.status === "loading") return <Loading />;
  if (state.status === "error") return <ErrorState error={state.error} />;
  return (
    <EntitiesView
      who={{
        key_id: "local",
        principal: "Local viewer",
        entity: null,
        role: "coordinator",
      }}
      entities={state.data}
    />
  );
}

function ChainPage() {
  const state = useAsync(() => getChain(), "chain");
  if (state.status === "loading") return <Loading />;
  if (state.status === "error") return <ErrorState error={state.error} />;
  return <ChainView chain={state.data} />;
}

function BackupsPage() {
  const state = useAsync(() => getChain(), "backups-chain");
  const chain: VerifyChainResult | null =
    state.status === "ok" ? state.data : null;
  return (
    <>
      <PageHeader
        title="Backups"
        description="Backup files are verified by the engine's ops code, not by the read-only viewer."
      />
      {chain && (
        <p className="mb-6 text-sm text-ink-soft">
          The live chain is{" "}
          <span className={chain.ok ? "font-semibold text-ok" : "font-semibold text-destructive"}>
            {chain.ok ? "intact" : "broken"}
          </span>{" "}
          ({chain.checked} events · {chain.entities} entities). A backup is
          accepted only when it matches this live ledger's chain head.
        </p>
      )}
      <Card className="border-dashed">
        <CardHeader>
          <CardTitle>Backup status is not in the read-only API</CardTitle>
        </CardHeader>
        <CardContent className="space-y-2 text-sm text-ink-soft">
          <p>
            The local viewer API v1 exposes the live chain, not the backup
            directory. Listing or verifying a backup file is an operator action
            on the machine that runs the ledger.
          </p>
          <p className="text-xs text-ink-muted">
            Read-only. Nothing here takes a backup or restores one.
          </p>
        </CardContent>
      </Card>
    </>
  );
}

function ApprovalsPage() {
  const state = useAsync(() => getApprovals(), "approvals");
  if (state.status === "loading") return <Loading />;
  if (state.status === "error") return <ErrorState error={state.error} />;
  return <ApprovalsView result={state.data} />;
}

function TrialReportPage() {
  return (
    <>
      <PageHeader
        title="Trial report"
        description="Reads-before-writes, stale refusals, and recorded-vs-made promises."
      />
      <Card className="border-dashed">
        <CardHeader>
          <CardTitle>Trial report is not in the read-only API</CardTitle>
        </CardHeader>
        <CardContent className="space-y-2 text-sm text-ink-soft">
          <p>
            The local viewer API v1 does not expose the fleet trial report. Run
            it on the machine that runs the ledger with{" "}
            <span className="font-mono text-xs">
              python -m ledger.ops_cli trial-report
            </span>
            .
          </p>
        </CardContent>
      </Card>
    </>
  );
}

function SettingsPage({
  install,
  installPending,
}: {
  install: LocalInstallInfo | null;
  installPending: boolean;
}) {
  return (
    <SettingsView
      shell="local"
      email={null}
      identity={null}
      connections={[]}
      capabilities={LOCAL_CAPABILITIES}
      install={install}
      installLoading={installPending}
    />
  );
}

/** A skeleton the size of the real content, so a slow ledger does not flash an
 *  empty card or false "unavailable" text while /api/meta is in flight. */
function Loading() {
  return (
    <>
      <span className="sr-only">Reading the ledger…</span>
      <div className="space-y-6" aria-busy="true" aria-live="polite">
        <div className="space-y-2">
          <div className="h-7 w-40 animate-pulse rounded bg-bg-tint" />
          <div className="h-4 w-56 animate-pulse rounded bg-bg-tint" />
        </div>
        <div className="grid gap-6 md:grid-cols-3">
          {[0, 1, 2].map((i) => (
            <Card key={i}>
              <CardHeader>
                <div className="h-4 w-28 animate-pulse rounded bg-bg-tint" />
              </CardHeader>
              <CardContent className="space-y-3">
                <div className="h-8 w-20 animate-pulse rounded bg-bg-tint" />
                <div className="h-3 w-36 animate-pulse rounded bg-bg-tint" />
              </CardContent>
            </Card>
          ))}
        </div>
        <Card>
          <CardContent className="space-y-4 p-6">
            {[0, 1, 2, 3].map((i) => (
              <div key={i} className="h-4 w-full animate-pulse rounded bg-bg-tint" />
            ))}
          </CardContent>
        </Card>
      </div>
    </>
  );
}

function ErrorState({ error }: { error: string }) {
  return (
    <>
      <PageHeader title="Ledger unavailable" />
      <Card className="border-destructive/40">
        <CardHeader>
          <CardTitle>Could not read the ledger</CardTitle>
        </CardHeader>
        <CardContent className="text-sm text-ink-soft">{error}</CardContent>
      </Card>
    </>
  );
}

function FatalState({ error }: { error: string }) {
  const isVersion = error.includes("API v");
  return (
    <div className="viewer-shell flex min-h-screen items-center justify-center bg-background px-6 text-foreground">
      <Card className="max-w-xl">
        <CardHeader>
          <CardTitle>
            {isVersion ? "Viewer and engine differ" : "Viewer could not start"}
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 text-sm text-ink-soft">
          <p>{error}</p>
          <p className="text-xs text-ink-muted">
            The page stopped instead of showing partial data. Rebuild the viewer
            and the engine from the same release, then reload.
          </p>
        </CardContent>
      </Card>
    </div>
  );
}
