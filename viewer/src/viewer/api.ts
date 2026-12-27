import { toEventRow, toItemRow, type EventRow, type ItemRow } from "@/lib/ledger/view";
import type { LedgerEvent, VerifyChainResult } from "@/lib/ledger/types";
import {
  VIEWER_API_VERSION,
  type ApprovalsResult,
  type EntityEntry,
  type LocalInstallInfo,
} from "@/lib/viewer/models";

/**
 * The local viewer's data access. It talks only to same-origin, read-only JSON
 * under `/api/...`, served by the ledger engine on the same loopback listener
 * as `/mcp`. There is no key, no session and no Supabase: access follows the
 * machine, and the engine refuses a non-loopback peer.
 *
 * The shapes are the contract in `docs/local-viewer-api.md`. The engine only
 * carries the version marker on `/api/meta`; the viewer checks it once at start
 * and stops plainly on a mismatch instead of half-rendering.
 */

export const EXPECTED_API_VERSION = VIEWER_API_VERSION;

export class ApiUnavailableError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ApiUnavailableError";
  }
}

export class ApiVersionError extends Error {
  constructor(public readonly got: number | null) {
    super(
      `The viewer expects ledger API v${EXPECTED_API_VERSION} but the engine ` +
        `answered v${got ?? "unknown"}. Upgrade the engine and the viewer ` +
        `together.`,
    );
    this.name = "ApiVersionError";
  }
}

async function apiGet<T>(path: string): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      headers: { Accept: "application/json" },
      cache: "no-store",
    });
  } catch {
    throw new ApiUnavailableError(
      "The ledger engine did not answer. Start it, then reload this page.",
    );
  }
  const text = await response.text();
  if (!response.ok) {
    let message = `The ledger engine answered ${response.status}.`;
    try {
      const parsed = JSON.parse(text) as { error?: { message?: string } };
      if (parsed.error?.message) message = parsed.error.message;
    } catch {
      // keep the status message
    }
    throw new ApiUnavailableError(message);
  }
  try {
    return JSON.parse(text) as T;
  } catch {
    throw new ApiUnavailableError("The ledger engine did not return JSON.");
  }
}

// -- raw contract shapes (docs/local-viewer-api.md) --------------------------

interface RawMeta {
  api_version: number;
  viewer: string;
  read_only: boolean;
  scope: string;
  entities: string[];
  counts: { open: number; closed: number; total: number; events: number };
  generated_at: string;
  engine_version?: string;
  database_path?: string;
}

interface RawItem {
  item: string;
  entity?: string;
  status: string;
  label: string;
  owner: string;
  title?: string | null;
  due?: string | null;
  kind?: string | null;
  source?: string | null;
  created_seq?: number;
  version_token?: string;
}

interface RawEvent {
  seq: number;
  id: string;
  at: string;
  entity: string;
  item: string;
  actor: string;
  type: string;
  data: Record<string, unknown>;
  source?: string | null;
}

interface RawItems {
  status: string;
  limit: number;
  items: RawItem[];
  next_cursor: string | null;
  truncated: boolean;
}

interface RawItemDetail {
  item: RawItem;
  events: RawEvent[];
  truncated: boolean;
}

interface RawEntity {
  entity: string;
  name: string | null;
  policy?: string;
  created_at?: string;
  revoked_at?: string | null;
  open: number;
  closed: number;
  total: number;
  chain_head: string | null;
}

interface RawEntities {
  entities: RawEntity[];
  generated_at: string;
}

interface RawApprovalPending {
  seq: number;
  id: string;
  at: string;
  entity: string;
  item: string;
  actor: string;
  type: string;
  data: unknown;
}

interface RawApprovalHistory {
  event_id: string;
  entity: string;
  item: string;
  type: string;
  approver: string | null;
  consumed_at: string;
}

interface RawApprovals {
  pending: RawApprovalPending[];
  history: RawApprovalHistory[];
  problems: string[];
  generated_at: string;
}

// -- typed, view-ready accessors ---------------------------------------------

export async function getMeta(): Promise<LocalInstallInfo> {
  const meta = await apiGet<RawMeta>("/api/meta");
  if (meta.api_version !== EXPECTED_API_VERSION) {
    throw new ApiVersionError(meta.api_version ?? null);
  }
  return {
    apiVersion: meta.api_version,
    viewer: meta.viewer,
    readOnly: meta.read_only,
    scope: meta.scope,
    entities: meta.entities ?? [],
    counts: meta.counts ?? { open: 0, closed: 0, total: 0, events: 0 },
    generatedAt: meta.generated_at,
    engineVersion: meta.engine_version,
    databasePath: meta.database_path,
  };
}

export interface ItemsPage {
  rows: ItemRow[];
  nextCursor: string | null;
  truncated: boolean;
}

export async function getItems(opts: {
  status?: "open" | "closed" | "all";
  entity?: string;
  after?: string;
  limit?: number;
} = {}): Promise<ItemsPage> {
  const q = new URLSearchParams();
  if (opts.status) q.set("status", opts.status);
  if (opts.entity) q.set("entity", opts.entity);
  if (opts.after) q.set("after", opts.after);
  if (opts.limit) q.set("limit", String(opts.limit));
  const suffix = q.toString();
  const page = await apiGet<RawItems>(`/api/items${suffix ? `?${suffix}` : ""}`);
  return {
    rows: page.items.map((item) => toItemRow(item)),
    nextCursor: page.next_cursor,
    truncated: page.truncated,
  };
}

export async function getItem(
  id: string,
  opts: { eventsLimit?: number } = {},
): Promise<{ item: ItemRow | null; events: EventRow[]; truncated: boolean }> {
  const q = new URLSearchParams();
  if (opts.eventsLimit) q.set("events_limit", String(opts.eventsLimit));
  const suffix = q.toString();
  const detail = await apiGet<RawItemDetail | null>(
    `/api/items/${encodeURIComponent(id)}${suffix ? `?${suffix}` : ""}`,
  );
  if (!detail || !detail.item) return { item: null, events: [], truncated: false };
  return {
    item: toItemRow(detail.item),
    events: (detail.events ?? []).map((event) =>
      toEventRow(event as unknown as LedgerEvent),
    ),
    truncated: detail.truncated,
  };
}

export async function getEntities(): Promise<EntityEntry[]> {
  const data = await apiGet<RawEntities>("/api/entities");
  return (data.entities ?? []).map((e) => ({
    entity: e.entity,
    name: e.name,
    counts: { open: e.open, closed: e.closed, total: e.total },
  }));
}

export function getChain(entity?: string): Promise<VerifyChainResult> {
  return apiGet<VerifyChainResult>(
    entity ? `/api/chain?entity=${encodeURIComponent(entity)}` : "/api/chain",
  );
}

export async function getApprovals(entity?: string): Promise<ApprovalsResult> {
  const data = await apiGet<RawApprovals>(
    entity ? `/api/approvals?entity=${encodeURIComponent(entity)}` : "/api/approvals",
  );
  const queue = (data.pending ?? []).map((e) => ({
    event_id: e.id,
    item: e.item,
    type: e.type,
    entity: e.entity,
    approver: e.actor,
    authorised_at: e.at,
    expires_at: null,
    action: e.data,
  }));
  return {
    queue,
    history: data.history ?? [],
    queue_count: queue.length,
    history_count: (data.history ?? []).length,
  };
}
