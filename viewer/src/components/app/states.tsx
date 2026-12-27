import Link from "next/link";
import { Inbox, type LucideIcon } from "lucide-react";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

/**
 * Empty states teach: an icon, a plain title, one sentence on what would be
 * here and why it is not, and the one useful next step.
 */
export function EmptyState({
  title,
  body,
  action,
  icon: Icon = Inbox,
}: {
  title: string;
  body: string;
  action?: { href: string; label: string };
  icon?: LucideIcon;
}) {
  return (
    <Card>
      <CardContent className="flex flex-col items-center gap-3 px-6 py-12 text-center">
        <span
          aria-hidden="true"
          className="flex h-11 w-11 items-center justify-center rounded-full bg-bg-tint text-ink-muted"
        >
          <Icon className="h-5 w-5" />
        </span>
        <p className="text-base font-semibold text-ink">{title}</p>
        <p className="max-w-sm text-sm text-ink-muted">{body}</p>
        {action && (
          <Link
            href={action.href}
            className="mt-1 text-sm font-semibold text-brand underline underline-offset-4 hover:text-ink"
          >
            {action.label}
          </Link>
        )}
      </CardContent>
    </Card>
  );
}

export function LedgerErrorCard({ message }: { message: string }) {
  return (
    <Card role="alert" className="border-destructive/40">
      <CardHeader>
        <CardTitle>Ledger error</CardTitle>
      </CardHeader>
      <CardContent className="text-sm text-ink-soft">{message}</CardContent>
    </Card>
  );
}

export function StubCard({
  title,
  body,
}: {
  title: string;
  body: string;
}) {
  return (
    <Card className="border-dashed">
      <CardHeader>
        <CardTitle>{title}</CardTitle>
      </CardHeader>
      <CardContent className="space-y-2 text-sm text-ink-soft">
        <p>{body}</p>
        <p className="text-xs text-ink-muted">
          Needs the approved Phase 2 read extension (after the M8 install).
        </p>
      </CardContent>
    </Card>
  );
}
