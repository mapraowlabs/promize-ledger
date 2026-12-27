/**
 * View models shared by the two viewer shells (cloud and local).
 *
 * Every shape here is derived from the ledger's own types
 * (`src/lib/ledger/types.ts`) or from the access layer's read-model results
 * (`ledger/access.py`, `ledger/ops.py`, `ledger/trial_report.py`). The local
 * viewer reads them as same-origin JSON under `/api/...`; the cloud viewer
 * reads them through the server-only MCP client. Neither shell widens access:
 * these are the fields the key already returned, relabelled.
 */

import type {
  LedgerItem,
  VerifyChainProblem,
  VerifyChainResult,
  WhoAmI,
} from "@/lib/ledger/types";

export type { ItemRow, EventRow } from "@/lib/ledger/view";

/** The capabilities a shell grants the shared viewer UI. */
export interface ViewerCapabilities {
  /** Cloud only: add, switch and remove ledger connections. */
  manageConnections: boolean;
  /** Cloud only: a sign-out control in the user menu. */
  signOut: boolean;
  /** Cloud only: the account/user menu. */
  userMenu: boolean;
  /** Cloud only: show the signed-in email in the shell. */
  showEmail: boolean;
  /** Admin: rename an entity's display name. Off in the local viewer. */
  renameEntity: boolean;
}

/** Entity list with per-entity open/closed/total counts (`list_entities`). */
export interface EntityCounts {
  open: number;
  closed: number;
  total: number;
}

export interface EntityEntry {
  entity: string;
  name: string | null;
  counts: EntityCounts;
}

export interface ListEntitiesResult {
  entities: EntityEntry[];
  /** The caller's own identity, when the endpoint includes it. */
  who?: WhoAmI;
}

/** A full approvals row (a reader/writer, or the shared scope). */
export interface ApprovalEntry {
  event_id: string;
  item: string;
  type: string;
  entity: string;
  approver: string | null;
  authorised_at: string;
  expires_at: string | null;
  action: unknown;
}

/** The coordinator roll-up hides approver names and action payloads. */
export interface PublicApprovalEntry {
  event_id: string;
  item: string;
  type: string;
  authorised_at: string;
}

export interface ApprovalHistoryEntry {
  event_id: string;
  item: string;
  type: string;
  entity: string;
  approver: string | null;
  consumed_at: string;
}

export interface PublicApprovalHistoryEntry {
  event_id: string;
  item: string;
  type: string;
  consumed_at: string;
}

export interface ApprovalsResult {
  queue: (ApprovalEntry | PublicApprovalEntry)[];
  history: (ApprovalHistoryEntry | PublicApprovalHistoryEntry)[];
  queue_count: number;
  history_count: number;
}

/** The chain report shared by `verify_chain`, `backup_status` and the report. */
export interface ChainReport {
  ok: boolean;
  checked: number;
  entities: number;
  problems: VerifyChainProblem[];
  heads?: Record<string, string>;
  counts?: Record<string, number>;
  by_entity?: Record<string, unknown>;
}

export interface BackupInfo {
  path: string;
  name: string;
  at: string;
  bytes: number;
}

export interface BackupVerified {
  ok: boolean;
  content_matches: boolean;
  backup_version: number | null;
  live_version: number | null;
  problems: string[];
}

/** `backup_status`: the one newest backup, its chain and whether it matches. */
export interface BackupStatusResult {
  ok: boolean;
  backup: BackupInfo | null;
  chain: ChainReport | null;
  verified: BackupVerified | null;
  reason: string | null;
}

/** `trial_report`: the M7 measurement report, rendered to Markdown. */
export interface TrialReportResult {
  ok: boolean;
  db?: string;
  markdown?: string;
  chain?: {
    ok: boolean;
    checked: number;
    entities: number;
    problems: VerifyChainProblem[];
  };
  error?: string;
}

/** `GET /api/overview`: the one page a reader can land on and understand. */
export interface OverviewResult {
  connection: { label: string; role: string; entity: string | null };
  who: WhoAmI;
  counts: EntityCounts;
  chain: VerifyChainResult;
  open_items: LedgerItem[];
  next_cursor: string | null;
}

/** `GET /api/meta`: who and what the local viewer is, plus roll-up counts. */
export interface LocalInstallInfo {
  /** The API/bundle contract version the engine implements. */
  apiVersion: number;
  viewer: string;
  readOnly: boolean;
  /** Human label for the read scope, e.g. "all entities". */
  scope: string;
  /** Live entity names, for the install panel. */
  entities: string[];
  counts: { open: number; closed: number; total: number; events: number };
  generatedAt: string;
  /** Present once the engine reports it; older engines omit both. */
  engineVersion?: string;
  databasePath?: string;
}

/**
 * Every local `/api/...` response is the payload plus this one field, so a
 * stale bundle and a newer engine can detect each other before half-rendering.
 */
export const VIEWER_API_VERSION = 1;

export type ApiEnvelope<T> = T & { api_version: number };
