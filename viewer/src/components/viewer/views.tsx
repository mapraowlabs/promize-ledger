"use client";

import type { ReactNode } from "react";

import { PageHeader } from "@/components/app/page-header";
import { EmptyState, LedgerErrorCard } from "@/components/app/states";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import type { ItemRow, EventRow } from "@/lib/ledger/view";
import type {
  VerifyChainProblem,
  VerifyChainResult,
  WhoAmI,
} from "@/lib/ledger/types";
import type {
  ApprovalsResult,
  BackupStatusResult,
  EntityEntry,
  LocalInstallInfo,
  TrialReportResult,
} from "@/lib/viewer/models";
import { formatWhen } from "@/lib/utils";

/**
 * The shared viewer content, one implementation for both shells.
 *
 * Every component here is a pure function of plain data: no fetch, no
 * Supabase, no key file, no `server-only`. The cloud pages pass data fetched
 * on the server; the local viewer passes data fetched from same-origin
 * `/api/...`. This is what makes the two builds one viewer codebase.
 */

type Link = { href: string; label: string };

export function OverviewView({
  connectionLabel,
  role,
  openCount,
  more,
  openItems,
  who,
  chain,
  openError,
}: {
  connectionLabel: string;
  role: string;
  openCount: number | null;
  more: boolean;
  openItems: ItemRow[];
  who: WhoAmI | null;
  chain: VerifyChainResult | null;
  openError?: string;
}) {
  return (
    <>
      <PageHeader
        title="Overview"
        description={`${connectionLabel} · ${role}`}
      />

      <div className="grid gap-6 md:grid-cols-3">
        <Card>
          <CardHeader>
            <CardTitle>Open items</CardTitle>
          </CardHeader>
          <CardContent>
            <p className="text-3xl font-extrabold">
              {openCount === null ? "—" : openCount}
            </p>
            <p className="mt-1 text-xs text-ink-muted">
              {more ? "more available" : "first page"}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Chain</CardTitle>
          </CardHeader>
          <CardContent>
            {chain ? (
              <>
                <p
                  className={`text-3xl font-extrabold ${
                    chain.ok ? "text-ok" : "text-destructive"
                  }`}
                >
                  {chain.ok ? "Verified" : "Broken"}
                </p>
                <p className="mt-1 text-xs text-ink-muted">
                  {chain.checked} events · {chain.entities} entities
                </p>
              </>
            ) : (
              <p className="text-sm text-ink-muted">unavailable</p>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Principal</CardTitle>
          </CardHeader>
          <CardContent>
            {who ? (
              <>
                <p className="font-mono text-sm">{who.principal}</p>
                <p className="mt-1 text-xs text-ink-muted">
                  {who.role} · {who.entity ?? "all entities"}
                </p>
              </>
            ) : (
              <p className="text-sm text-ink-muted">unavailable</p>
            )}
          </CardContent>
        </Card>
      </div>

      {openError && (
        <div className="mt-6">
          <LedgerErrorCard message={openError} />
        </div>
      )}

      {openItems.length > 0 && (
        <Card className="mt-6">
          <CardHeader>
            <CardTitle>Still open</CardTitle>
          </CardHeader>
          <CardContent>
            <ul className="divide-y divide-line">
              {openItems.map((item) => (
                <li key={item.item} className="py-3">
                  <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
                    <a
                      href={`/app/items/${encodeURIComponent(item.item)}`}
                      className="min-w-0 truncate text-sm font-semibold hover:underline"
                    >
                      {item.label}
                    </a>
                    <span className="shrink-0 font-mono text-xs text-ink-muted">
                      {item.item}
                    </span>
                  </div>
                  <p className="mt-0.5 text-xs text-ink-muted">
                    {item.owner} · due {item.due ?? "—"}
                  </p>
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}
    </>
  );
}

export function ItemsView({
  rows,
  nextCursor,
  status = "open",
  error,
}: {
  rows: ItemRow[];
  nextCursor: string | null;
  status?: string;
  error?: string;
}) {
  return (
    <>
      <PageHeader
        title="Items"
        description={
          status === "open"
            ? "Open commitments."
            : `Commitments with status ${status}.`
        }
      />

      {error && <LedgerErrorCard message={error} />}

      {!error && rows.length === 0 && (
        <EmptyState
          title="Nothing here yet"
          body={`No items with status ${status} are recorded in this ledger.`}
        />
      )}

      {rows.length > 0 && (
        <Card className="overflow-hidden">
          <CardContent className="p-0">
            <div className="table-wrap">
              <table className="data-table table-fixed min-w-[44rem]">
                <colgroup>
                  <col style={{ width: "38%" }} />
                  <col style={{ width: "14%" }} />
                  <col style={{ width: "12%" }} />
                  <col style={{ width: "16%" }} />
                  <col style={{ width: "20%" }} />
                </colgroup>
                <thead>
                  <tr>
                    <th scope="col">Label</th>
                    <th scope="col">Owner</th>
                    <th scope="col">Status</th>
                    <th scope="col" className="num">
                      Due
                    </th>
                    <th scope="col">Item</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((item) => (
                    <tr key={item.item}>
                      <td>
                        <a
                          href={`/app/items/${encodeURIComponent(item.item)}`}
                          title={item.label}
                          className="block truncate font-semibold hover:underline"
                        >
                          {item.label}
                        </a>
                      </td>
                      <td>
                        <span className="block truncate" title={item.owner}>
                          {item.owner}
                        </span>
                      </td>
                      <td>
                        <span className="block truncate">{item.status}</span>
                      </td>
                      <td className="num">{item.due ?? "—"}</td>
                      <td>
                        <span
                          className="block truncate font-mono text-xs text-ink-muted"
                          title={item.item}
                        >
                          {item.item}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </CardContent>
        </Card>
      )}

      {nextCursor && (
        <p className="mt-4 text-xs text-ink-muted">
          More items available; paging is a later task.
        </p>
      )}
    </>
  );
}

export function ItemDetailView({
  itemId,
  item,
  events,
  notFound,
  error,
}: {
  itemId: string;
  item: ItemRow | null;
  events: EventRow[];
  notFound?: boolean;
  error?: string;
}) {
  if (error) {
    return (
      <>
        <PageHeader title="Item" />
        <LedgerErrorCard message={error} />
      </>
    );
  }
  if (notFound || !item) {
    return (
      <>
        <PageHeader title="Item" />
        <EmptyState
          title="Not found"
          body={`No item ${itemId} in this connection.`}
          action={{ href: "/app/items", label: "Back to items" }}
        />
      </>
    );
  }

  return (
    <>
      <PageHeader title={item.label} description={item.item}>
        <a href="/app/items" className="text-sm font-semibold underline">
          Back to items
        </a>
      </PageHeader>

      <div className="grid items-start gap-6 md:grid-cols-3">
        <Card className="md:col-span-1">
          <CardHeader>
            <CardTitle>Details</CardTitle>
          </CardHeader>
          <CardContent>
            <dl className="space-y-2 text-sm">
              <DetailRow label="Owner" value={item.owner} />
              <DetailRow label="Status" value={item.status} />
              <DetailRow label="Due" value={item.due ?? "—"} />
              {item.title && <DetailRow label="Title" value={item.title} />}
              {item.entity && <DetailRow label="Entity" value={item.entity} />}
              {item.kind && <DetailRow label="Kind" value={item.kind} />}
            </dl>
          </CardContent>
        </Card>

        <Card className="md:col-span-2">
          <CardHeader>
            <CardTitle>History</CardTitle>
          </CardHeader>
          <CardContent>
            {events.length === 0 ? (
              <p className="text-sm text-ink-muted">
                No history returned. A coordinator key sees no event data by
                design; use a per-entity reader for full detail.
              </p>
            ) : (
              <ul className="divide-y divide-line">
                {events.map((event) => (
                  <li key={event.seq} className="py-3">
                    <div className="flex items-center justify-between gap-4">
                      <span className="font-mono text-xs text-ink-muted">
                        #{event.seq}
                      </span>
                      <span className="text-xs text-ink-muted">
                        {formatWhen(event.at)}
                      </span>
                    </div>
                    <p className="mt-1 text-sm font-semibold">{event.type}</p>
                    <p className="text-xs text-ink-muted">
                      {event.actor} · {event.summary}
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      </div>
    </>
  );
}

function DetailRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-baseline justify-between gap-4">
      <dt className="text-ink-muted">{label}</dt>
      <dd className="text-right font-medium">{value}</dd>
    </div>
  );
}

export function EntitiesView({
  who,
  entities,
  error,
}: {
  who: WhoAmI | null;
  entities: EntityEntry[] | null;
  error?: string;
}) {
  return (
    <>
      <PageHeader
        title="Entities"
        description="Entities are hard boundaries; a key binds to one."
      />

      {error && <LedgerErrorCard message={error} />}

      <Card>
        <CardHeader>
          <CardTitle>This connection</CardTitle>
        </CardHeader>
        <CardContent className="text-sm">
          {who ? (
            <dl className="space-y-2">
              <DetailRow label="Principal" value={who.principal} />
              <DetailRow label="Role" value={who.role} />
              <DetailRow label="Entity" value={who.entity ?? "all entities"} />
            </dl>
          ) : (
            <p className="text-ink-muted">unavailable</p>
          )}
        </CardContent>
      </Card>

      <Card className="mt-6 overflow-hidden">
        <CardHeader>
          <CardTitle>Entities and counts</CardTitle>
        </CardHeader>
        <CardContent className="p-0">
          {entities && entities.length > 0 ? (
            <div className="table-wrap">
              <table className="data-table table-fixed min-w-[36rem]">
                <colgroup>
                  <col style={{ width: "26%" }} />
                  <col style={{ width: "30%" }} />
                  <col style={{ width: "14%" }} />
                  <col style={{ width: "14%" }} />
                  <col style={{ width: "16%" }} />
                </colgroup>
                <thead>
                  <tr>
                    <th scope="col">Entity</th>
                    <th scope="col">Name</th>
                    <th scope="col" className="num">
                      Open
                    </th>
                    <th scope="col" className="num">
                      Closed
                    </th>
                    <th scope="col" className="num">
                      Total
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {entities.map((e) => (
                    <tr key={e.entity}>
                      <td>
                        <span
                          className="block truncate font-mono text-xs"
                          title={e.entity}
                        >
                          {e.entity}
                        </span>
                      </td>
                      <td>
                        <span className="block truncate" title={e.name ?? undefined}>
                          {e.name ?? "—"}
                        </span>
                      </td>
                      <td className="num">{e.counts.open}</td>
                      <td className="num">{e.counts.closed}</td>
                      <td className="num">{e.counts.total}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="p-6 text-sm text-ink-muted">
              {error ? "unavailable" : "No entities returned."}
            </p>
          )}
        </CardContent>
      </Card>
    </>
  );
}

export function ChainView({
  chain,
  error,
}: {
  chain: VerifyChainResult | null;
  error?: string;
}) {
  return (
    <>
      <PageHeader
        title="Chain"
        description="Per-entity hash chain verification."
      />

      {error && <LedgerErrorCard message={error} />}

      {chain && (
        <>
          <div className="grid gap-6 md:grid-cols-3">
            <Card>
              <CardHeader>
                <CardTitle>Verdict</CardTitle>
              </CardHeader>
              <CardContent>
                <p
                  className={`text-3xl font-extrabold ${
                    chain.ok ? "text-ok" : "text-destructive"
                  }`}
                >
                  {chain.ok ? "Intact" : "Broken"}
                </p>
              </CardContent>
            </Card>
            <Card>
              <CardHeader>
                <CardTitle>Events checked</CardTitle>
              </CardHeader>
              <CardContent>
                <p className="text-3xl font-extrabold">{chain.checked}</p>
              </CardContent>
            </Card>
            <Card>
              <CardHeader>
                <CardTitle>Entities</CardTitle>
              </CardHeader>
              <CardContent>
                <p className="text-3xl font-extrabold">{chain.entities}</p>
              </CardContent>
            </Card>
          </div>

          {chain.problems.length > 0 && (
            <Card className="mt-6 border-destructive/40">
              <CardHeader>
                <CardTitle>Problems</CardTitle>
              </CardHeader>
              <CardContent>
                <ul className="space-y-2 text-sm">
                  {chain.problems.map((p: VerifyChainProblem, i: number) => (
                    <li key={i} className="font-mono text-xs">
                      {p.entity} #{p.seq}: {p.problem}
                    </li>
                  ))}
                </ul>
              </CardContent>
            </Card>
          )}
        </>
      )}
    </>
  );
}

export function BackupsView({
  result,
  error,
}: {
  result: BackupStatusResult | null;
  error?: string;
}) {
  return (
    <>
      <PageHeader
        title="Backups"
        description="The newest backup, its chain head, and whether it matches this ledger."
      />

      {error && <LedgerErrorCard message={error} />}

      {result && !result.backup && (
        <EmptyState
          title="No backup found"
          body="The engine has no backup file to report. The backup directory is not shown here."
        />
      )}

      {result?.backup && (
        <div className="grid gap-6 md:grid-cols-3">
          <Card>
            <CardHeader>
              <CardTitle>Latest backup</CardTitle>
            </CardHeader>
            <CardContent className="text-sm">
              <p className="font-mono text-xs">{result.backup.name}</p>
              <p className="mt-1 text-xs text-ink-muted">
                {formatWhen(result.backup.at)} ·{" "}
                {formatBytes(result.backup.bytes)}
              </p>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Backup chain</CardTitle>
            </CardHeader>
            <CardContent className="text-sm">
              <p
                className={`text-3xl font-extrabold ${
                  result.chain?.ok ? "text-ok" : "text-destructive"
                }`}
              >
                {result.chain?.ok ? "Intact" : "Broken"}
              </p>
              <p className="mt-1 text-xs text-ink-muted">
                {result.chain?.checked ?? 0} events ·{" "}
                {result.chain?.entities ?? 0} entities
              </p>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Verified as this ledger</CardTitle>
            </CardHeader>
            <CardContent className="text-sm">
              <p
                className={`text-3xl font-extrabold ${
                  result.verified?.ok ? "text-ok" : "text-destructive"
                }`}
              >
                {result.verified?.ok ? "Yes" : "No"}
              </p>
              <p className="mt-1 text-xs text-ink-muted">
                schema {result.verified?.backup_version ?? "—"} vs live{" "}
                {result.verified?.live_version ?? "—"}
              </p>
            </CardContent>
          </Card>
        </div>
      )}

      {result?.verified && result.verified.problems.length > 0 && (
        <Card className="mt-6 border-destructive/40">
          <CardHeader>
            <CardTitle>Problems</CardTitle>
          </CardHeader>
          <CardContent>
            <ul className="space-y-2 text-sm">
              {result.verified.problems.map((p: string, i: number) => (
                <li key={i} className="font-mono text-xs">
                  {p}
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}
    </>
  );
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes)) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
}

export function ApprovalsView({
  result,
  error,
}: {
  result: ApprovalsResult | null;
  error?: string;
}) {
  const queue = result?.queue ?? [];
  const history = result?.history ?? [];
  return (
    <>
      <PageHeader
        title="Approvals"
        description="The queue and audit history. Actions are disabled in v1."
      />

      {error && <LedgerErrorCard message={error} />}

      {result && (
        <>
          <Card>
            <CardHeader>
              <CardTitle>
                Queue ({result.queue_count}
                {result.queue_count > queue.length
                  ? `, showing ${queue.length}`
                  : ""}
                )
              </CardTitle>
            </CardHeader>
            <CardContent className="p-0">
              {queue.length === 0 ? (
                <p className="p-6 text-sm text-ink-muted">
                  No authorised action is waiting.
                </p>
              ) : (
                <ul className="divide-y divide-line">
                  {queue.map((entry) => (
                    <li key={entry.event_id} className="px-6 py-3 text-sm">
                      <p className="font-semibold">{entry.type}</p>
                      <p className="font-mono text-xs text-ink-muted">
                        {entry.item}
                        {"entity" in entry && entry.entity
                          ? ` · ${entry.entity}`
                          : ""}
                        {"approver" in entry && entry.approver
                          ? ` · ${entry.approver}`
                          : ""}
                      </p>
                      <p className="mt-1 text-xs text-ink-muted">
                        authorised {formatWhen(entry.authorised_at)}
                      </p>
                    </li>
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>

          <Card className="mt-6">
            <CardHeader>
              <CardTitle>Consumed history ({result.history_count})</CardTitle>
            </CardHeader>
            <CardContent className="p-0">
              {history.length === 0 ? (
                <p className="p-6 text-sm text-ink-muted">
                  No approval has been consumed yet.
                </p>
              ) : (
                <ul className="divide-y divide-line">
                  {history.map((entry) => (
                    <li key={entry.event_id} className="px-6 py-3 text-sm">
                      <p className="font-semibold">{entry.type}</p>
                      <p className="font-mono text-xs text-ink-muted">
                        {entry.item}
                        {"entity" in entry && entry.entity
                          ? ` · ${entry.entity}`
                          : ""}
                        {"approver" in entry && entry.approver
                          ? ` · ${entry.approver}`
                          : ""}
                      </p>
                      <p className="mt-1 text-xs text-ink-muted">
                        consumed {formatWhen(entry.consumed_at)}
                      </p>
                    </li>
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>
        </>
      )}

      <p className="mt-6 text-xs text-ink-muted">
        Read-only v1: no open, transition or close from the web app.
      </p>
    </>
  );
}

export function TrialReportView({
  result,
  error,
}: {
  result: TrialReportResult | null;
  error?: string;
}) {
  return (
    <>
      <PageHeader
        title="Trial report"
        description="Reads-before-writes, stale refusals, and recorded-vs-made promises."
      />

      {error && <LedgerErrorCard message={error} />}

      {result && !result.ok && (
        <EmptyState
          title="Report unavailable"
          body={result.error ?? "The engine could not build the report."}
        />
      )}

      {result?.ok && result.markdown && (
        <Card>
          <CardContent className="overflow-x-auto p-6">
            <pre className="whitespace-pre-wrap font-mono text-xs leading-relaxed">
              {result.markdown}
            </pre>
          </CardContent>
        </Card>
      )}
    </>
  );
}

export function SettingsView({
  shell,
  email,
  identity,
  connections,
  capabilities,
  install,
  installLoading,
  children,
}: {
  shell: "cloud" | "local";
  email: string | null;
  identity: { principal: string; role: string; entity: string | null } | null;
  connections: {
    id: string;
    label: string;
    baseUrl: string;
    kind: string;
    role: string;
    keyFingerprint: string;
    isDefault: boolean;
    createdAt: string;
  }[];
  capabilities: {
    manageConnections: boolean;
    renameEntity: boolean;
  };
  install?: LocalInstallInfo | null;
  /** The local install values arrive after hydration; show a real loading state. */
  installLoading?: boolean;
  children?: ReactNode;
}) {
  return (
    <>
      <PageHeader
        title="Settings"
        description="Account, ledger connections, and what this viewer may read."
      />

      <div className="grid items-start gap-6 md:grid-cols-2">
        {shell === "local" ? (
          <InstallPanel install={install ?? null} loading={installLoading} />
        ) : (
          <Card>
            <CardHeader>
              <CardTitle>Account</CardTitle>
            </CardHeader>
            <CardContent className="text-sm">
              <p className="font-medium">{email ?? "signed in"}</p>
              <p className="mt-2 text-ink-muted">Ledger identity</p>
              {identity ? (
                <p className="font-mono text-xs">
                  {identity.principal} · {identity.role} ·{" "}
                  {identity.entity ?? "all entities"}
                </p>
              ) : (
                <p className="text-xs text-ink-muted">
                  No ledger identity mapped. Access is denied until an operator
                  adds one.
                </p>
              )}
              <p className="mt-3 text-xs text-ink-muted">
                Read-only. The viewer never holds a writer key.
              </p>
            </CardContent>
          </Card>
        )}

        <Card>
          <CardHeader>
            <CardTitle>Connections</CardTitle>
          </CardHeader>
          <CardContent>
            {connections.length === 0 ? (
              <p className="text-sm text-ink-muted">No connections yet.</p>
            ) : (
              <ul className="divide-y divide-line text-sm">
                {connections.map((c) => (
                  <li key={c.id} className="py-3">
                    <div className="flex items-center justify-between gap-3">
                      <span className="font-semibold">{c.label}</span>
                      <span className="text-xs text-ink-muted">
                        {c.isDefault ? "default" : ""}
                      </span>
                    </div>
                    <p className="font-mono text-xs text-ink-muted">
                      {c.baseUrl}
                    </p>
                    <p className="text-xs text-ink-muted">
                      {c.kind} · {c.role} · key {c.keyFingerprint} · added{" "}
                      {formatWhen(c.createdAt)}
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      </div>

      {!capabilities.renameEntity && (
        <Card className="mt-6 border-dashed">
          <CardHeader>
            <CardTitle>Rename an entity (admin)</CardTitle>
          </CardHeader>
          <CardContent className="text-sm text-ink-soft">
            <p>
              Renaming an entity changes its display name only; the id, its
              keys, its items and its chain are untouched. This is an operator
              action and is not available in the local viewer. Use{" "}
              <span className="font-mono text-xs">
                python -m ledger.admin_cli rename-entity
              </span>{" "}
              on the machine that runs the ledger.
            </p>
          </CardContent>
        </Card>
      )}

      {children}
    </>
  );
}

const INSTALL_ROWS = [
  "Engine version",
  "Viewer API",
  "Database",
  "Connection",
  "Access",
  "Counts",
];

function InstallPanel({
  install,
  loading,
}: {
  install: LocalInstallInfo | null;
  loading?: boolean;
}) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Local install</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        {loading ? (
          <div className="space-y-3" aria-busy="true" aria-live="polite">
            <span className="sr-only">Loading local install details…</span>
            {INSTALL_ROWS.map((label) => (
              <div key={label} className="flex items-center justify-between gap-4">
                <span className="text-ink-muted">{label}</span>
                <span className="h-4 w-32 animate-pulse rounded bg-bg-tint" />
              </div>
            ))}
          </div>
        ) : install ? (
          <>
            <DetailRow
              label="Engine version"
              value={install.engineVersion ?? "not reported"}
            />
            <DetailRow label="Viewer API" value={`v${install.apiVersion}`} />
            <DetailRow
              label="Database"
              value={install.databasePath ?? "not reported"}
            />
            <DetailRow
              label="Connection"
              value={`Local ledger · ${install.scope}`}
            />
            <DetailRow
              label="Access"
              value={install.readOnly ? "read-only, loopback" : "unknown"}
            />
            <DetailRow
              label="Counts"
              value={`${install.counts.open} open · ${install.counts.closed} closed · ${install.counts.events} events`}
            />
            <div>
              <p className="text-ink-muted">Entities</p>
              <p className="mt-1 font-mono text-xs">
                {install.entities.length ? install.entities.join(", ") : "none"}
              </p>
            </div>
          </>
        ) : (
          <p className="text-ink-muted">Install details unavailable.</p>
        )}
        <p className="text-xs text-ink-muted">
          Read-only. The local viewer reads the engine over loopback and holds no
          writer key.
        </p>
      </CardContent>
    </Card>
  );
}
