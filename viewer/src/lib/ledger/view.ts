import type { LedgerEvent, LedgerItem } from "./types";

/**
 * Reshape raw ledger results into view models for the app pages.
 *
 * Kept pure and server-agnostic so it can be unit-tested without a ledger.
 * Nothing here widens access: it only relabels what the key already returned.
 */

export interface ItemRow {
  item: string;
  label: string;
  title: string | null;
  owner: string;
  status: string;
  due: string | null;
  entity: string | null;
  kind: string | null;
  versionToken: string | null;
}

export function toItemRow(item: LedgerItem): ItemRow {
  return {
    item: item.item,
    label: item.label,
    title: item.title ?? null,
    owner: item.owner,
    status: item.status,
    due: item.due ?? null,
    entity: item.entity ?? null,
    kind: item.kind ?? null,
    versionToken: item.version_token ?? null,
  };
}

export interface EventRow {
  seq: number;
  at: string;
  actor: string;
  type: string;
  summary: string;
}

/** A short, human-readable summary of an event's data payload. */
export function summariseEvent(event: LedgerEvent): string {
  const data = event.data ?? {};
  const parts: string[] = [];
  for (const key of ["owner", "reason", "title", "label", "due", "external_ref"]) {
    const value = data[key];
    if (typeof value === "string" && value.trim()) {
      parts.push(`${key}: ${value.trim()}`);
    }
  }
  if (parts.length === 0) {
    const keys = Object.keys(data);
    return keys.length ? keys.join(", ") : "—";
  }
  return parts.join(" · ");
}

export function toEventRow(event: LedgerEvent): EventRow {
  return {
    seq: event.seq,
    at: event.at,
    actor: event.actor,
    type: event.type,
    summary: summariseEvent(event),
  };
}

export function isOpen(item: ItemRow): boolean {
  return item.status === "open";
}
