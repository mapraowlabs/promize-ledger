import type { ViewerCloudAdapter } from "./cloud-adapter";
import type { ViewerCapabilities } from "./models";

// The cloud-only identity/connection modules are not imported here: the shared
// shapes they resolve to live in `./cloud-adapter`.
export type {
  LedgerIdentity,
  ConnectionSummary,
  ViewerCloudAdapter,
} from "./cloud-adapter";
export type { ViewerCapabilities };

/**
 * The shell a viewer UI is running in.
 *
 * - `cloud`  — the hosted promize-cloud product: Supabase login required.
 * - `local`  — a ledger installed on your own machine: no sign-in, loopback
 *              only, hosted later by a `promize-ledger view` command.
 *
 * One viewer UI, two shells. The shared pages and components only ever see
 * this shape; they never import Supabase or the key file themselves.
 */
export type ViewerShell = "cloud" | "local";

/**
 * Everything the shared viewer UI needs, resolved by the active shell.
 *
 * `identity`, `connection` and `connections` come from the cloud adapter
 * contract (`./cloud-adapter`); the rest is what a shell adds on top. The
 * shared UI never imports the cloud modules that resolve them.
 */
export interface ViewerContext extends ViewerCloudAdapter {
  shell: ViewerShell;
  user: { id: string; email: string | null };
  /** Cloud only: the settings page may add or switch connections. */
  canManageConnections: boolean;
  /** What the active shell grants the shared viewer UI. */
  capabilities: ViewerCapabilities;
}

/**
 * The one place a shell decides what the viewer may show. Byte-for-byte the
 * same object in both shells except `manageConnections`/`signOut`/`userMenu`/
 * `showEmail`/`renameEntity`, so a local page can never inherit a cloud
 * affordance (a user menu, a sign-out button, an email) by accident.
 */
export const CLOUD_CAPABILITIES: ViewerCapabilities = {
  manageConnections: true,
  signOut: true,
  userMenu: true,
  showEmail: true,
  renameEntity: true,
};

export const LOCAL_CAPABILITIES: ViewerCapabilities = {
  manageConnections: false,
  signOut: false,
  userMenu: false,
  showEmail: false,
  renameEntity: false,
};
