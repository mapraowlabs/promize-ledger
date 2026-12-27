import { cn } from "@/lib/utils";

/**
 * The viewer's navigation, shared by the cloud shell and the local shell so the
 * labels, order and active styling exist once. Each shell renders its own link
 * element (Next `Link` in the cloud, a plain anchor locally) and passes the
 * active path in.
 */
export const VIEWER_NAV = [
  { href: "/app", label: "Overview" },
  { href: "/app/items", label: "Items" },
  { href: "/app/entities", label: "Entities" },
  { href: "/app/chain", label: "Chain" },
  { href: "/app/backups", label: "Backups" },
  { href: "/app/approvals", label: "Approvals" },
  { href: "/app/trial-report", label: "Trial report" },
  { href: "/app/settings", label: "Settings" },
] as const;

/** True when `pathname` is the item's route or a child of it. */
export function isActivePath(href: string, pathname: string): boolean {
  return href === "/app" ? pathname === "/app" : pathname.startsWith(href);
}

/**
 * One nav row: a stacked sidebar row on wide screens, a horizontal chip in the
 * scrollable top bar on narrow screens.
 */
export function navItemClass(active: boolean): string {
  return cn(
    "block shrink-0 whitespace-nowrap rounded-md px-3 py-2 text-sm font-semibold",
    "transition-colors md:w-full md:whitespace-normal",
    active
      ? "bg-brand-soft text-ink"
      : "text-ink-soft hover:bg-secondary hover:text-ink",
  );
}
