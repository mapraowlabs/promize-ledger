import type { LedgerConnection, LedgerRole } from "@/lib/ledger/types";

/**
 * The cloud adapter boundary.
 *
 * The shared viewer shows an identity and a list of connections, but it must
 * not import the cloud-only modules that resolve them (`@/lib/auth/map-user`,
 * `@/lib/connections/*`). This module owns the *structural* shapes the shared
 * UI needs, so `types.ts` and everything below it imports nothing cloud-only.
 *
 * A shell supplies these through `ViewerCloudAdapter`. The cloud shell maps its
 * `LedgerIdentity` and `ConnectionSummary` onto these shapes (they are
 * structurally identical, so the assignment is free); the local shell builds
 * them from the key file. Neither shape carries a secret.
 */

/** A ledger principal resolved for a signed-in user (mirrors map-user). */
export interface LedgerIdentity {
  principal: string;
  entity: string | null;
  role: LedgerRole;
}

/** A connection as shown in the UI. Never contains the ledger key. */
export interface ConnectionSummary {
  id: string;
  label: string;
  baseUrl: string;
  kind: "local" | "remote";
  role: LedgerRole;
  entity: string | null;
  keyFingerprint: string;
  isDefault: boolean;
  createdAt: string;
  lastSeenAt: string | null;
}

/**
 * What a shell resolves for the shared viewer UI. `connection` carries the
 * decrypted key for the server shell; it is never serialized to the browser.
 */
export interface ViewerCloudAdapter {
  identity: LedgerIdentity | null;
  connection: LedgerConnection | null;
  connections: ConnectionSummary[];
}
