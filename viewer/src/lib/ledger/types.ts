/**
 * Types for the promize.ai Commitment Ledger MCP surface.
 *
 * The local ledger answers only on loopback (127.0.0.1:8787) as JSON-RPC 2.0
 * at POST /mcp, with the key in `Authorization: Bearer <secret>`. A
 * cloud-hosted app reaches a ledger at a public HTTPS URL instead. These types
 * mirror `ledger/server.py` (TOOL_DEFS) and `ledger/access.py`.
 */

export type LedgerRole = "reader" | "coordinator";

/** A resolved connection with its key decrypted. Server-only; never serialized. */
export interface LedgerConnection {
  id: string;
  label: string;
  baseUrl: string;
  kind: "local" | "remote";
  role: LedgerRole;
  /** The entity this connection reads, or null for the coordinator roll-up. */
  entity: string | null;
  /** Decrypted ledger key. Never logged, never sent to the browser. */
  key: string;
}

/** A coordinator sees only these fields (PUBLIC_FIELDS in access.py). */
export interface PublicItem {
  item: string;
  label: string;
  owner: string;
  status: string;
  due?: string | null;
}

/** A reader sees the full item projection. */
export interface LedgerItem extends PublicItem {
  entity?: string;
  title?: string | null;
  kind?: string | null;
  source?: string | null;
  created_seq?: number;
  last_seq?: number;
  last_hash?: string;
  rev?: number;
  superseded_by?: string | null;
  version_token?: string;
}

export interface LedgerEvent {
  seq: number;
  id: string;
  at: string;
  v: number;
  entity: string;
  item: string;
  actor: string;
  type: string;
  data: Record<string, unknown>;
  source?: string | null;
  idem?: string | null;
  prev: string;
  hash: string;
}

export interface ListOpenResult {
  items: LedgerItem[];
  next_cursor: string | null;
}

export interface GetResult {
  item: LedgerItem | null;
  events: LedgerEvent[];
  next_cursor: string | null;
}

export interface VerifyChainProblem {
  entity: string;
  seq: number;
  problem: string;
  expected?: string;
  actual?: string;
}

export interface VerifyChainResult {
  ok: boolean;
  checked: number;
  entities: number;
  problems: VerifyChainProblem[];
}

export interface WhoAmI {
  key_id: string;
  principal: string;
  entity: string | null;
  role: LedgerRole;
}

export interface StatsResult {
  [key: string]: unknown;
}
