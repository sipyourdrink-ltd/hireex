import { Badge } from "@/components/ui/badge";
import { jobText, JOB_MESSAGE_KEYS } from "@/components/job-drawer";
import type { Locale } from "@/i18n";
import type { JobAction } from "@/lib/jobs-api";

type UserAction = JobAction | null | undefined;

const CONFIG: Record<JobAction, { messageKey: keyof typeof JOB_MESSAGE_KEYS; className: string }> = {
  open: {
    messageKey: "statusOpen",
    className: "bg-zinc-100 text-zinc-700 dark:bg-zinc-800/60 dark:text-zinc-300",
  },
  saved: {
    messageKey: "statusSaved",
    className: "bg-amber-50 text-amber-800 dark:bg-amber-950/40 dark:text-amber-300",
  },
  applied: {
    messageKey: "statusApplied",
    className: "bg-sky-50 text-sky-800 dark:bg-sky-950/40 dark:text-sky-300",
  },
  skipped: {
    messageKey: "statusSkipped",
    className: "bg-zinc-100 text-zinc-700 dark:bg-zinc-800/60 dark:text-zinc-300",
  },
  interview: {
    messageKey: "statusInterview",
    className: "bg-indigo-50 text-indigo-800 dark:bg-indigo-950/40 dark:text-indigo-300",
  },
  offer: {
    messageKey: "statusOffer",
    className: "bg-emerald-50 text-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300",
  },
  rejected: {
    messageKey: "statusRejected",
    className: "bg-rose-50 text-rose-800 dark:bg-rose-950/40 dark:text-rose-300",
  },
};

export function UserActionBadge({
  action,
  locale,
  justChanged,
}: {
  action: UserAction;
  locale?: Locale;
  /** When true, adds data-just-changed so the pulse-once animation runs. */
  justChanged?: boolean;
}) {
  if (!action) return <Badge variant="outline">—</Badge>;
  const cfg = CONFIG[action];
  const label = locale ? jobText(locale, JOB_MESSAGE_KEYS[cfg.messageKey]) : action;
  return (
    <span
      data-testid="user-action-badge"
      data-action={action}
      data-just-changed={justChanged ? "true" : undefined}
      className={`inline-block rounded-md px-2 py-0.5 text-xs font-medium ${cfg.className}`}
    >
      {label}
    </span>
  );
}

