/* Global command palette (Cmd+K / Ctrl+K).
 *
 * Scope: the job-hunt triage workflow. Action priority matches the ticket
 * #32 spec — workflow marks first (applied/skipped/next/interview/offer/
 * archived), then filter toggles, then navigation, then process controls
 * and a handful of power-user actions (copy URL, focus search, open
 * shortcuts help).
 *
 * Actions that depend on /jobs page state (selection, filter hook) are
 * fed in via ``useCommandPalette().jobsContext``; when the bridge is
 * absent (we're not on /jobs) the related actions render disabled. Every
 * other action is universal.
 *
 * Keyword hints (``keywords``) are stuffed into the cmdk ``value`` so
 * fuzzy search surfaces the right item for common synonyms ("remote",
 * "filter", "archive", …). */
"use client";

import * as React from "react";
import { Command } from "cmdk";
import { useLocale, useTranslations } from "next-intl";
import { useRouter } from "next/navigation";
import { useQueryClient } from "@tanstack/react-query";
import {
  Archive,
  Ban,
  Bot,
  Briefcase,
  CheckCircle2,
  Clock,
  Download,
  Eraser,
  Filter,
  Gauge,
  HelpCircle,
  Keyboard,
  Link2,
  Pause,
  Play,
  RefreshCw,
  Search,
  Settings,
  Square,
  Star,
  Trophy,
  Users,
  XCircle,
  Zap,
} from "lucide-react";
import { toast } from "sonner";

import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { RTL_LOCALES, type Locale } from "@/i18n/config";
import {
  pauseAgent,
  resumeAgent,
  startAgent,
  stopAgent,
} from "@/lib/agent/api";
import { procAction, rescore } from "@/lib/api";
import { cn } from "@/lib/utils";
import {
  useCommandPalette,
  type BulkMarkTarget,
  type PaletteAction,
} from "@/hooks/use-command-palette";

/* MT-177: NAV stores translation keys (`nav.<id>`) instead of literal
 * labels so RU/HE/ES/PL pick up localised entries at render time. The
 * EN keyword aliases stay alongside as language-agnostic match boosts
 * (typing "wfh" still finds "remote" even on a localised palette). */
type NavTarget = {
  id: string;
  /** Key under `app.command_palette.nav` (e.g. `applied`). */
  labelKey: string;
  href: string;
  icon: React.ComponentType<{ className?: string }>;
  /** Static keyword aliases — shipped EN-only since the cmdk fuzzy match
   *  is character-based; localised aliases come from the rendered label. */
  keywords?: readonly string[];
};

const NAV: readonly NavTarget[] = [
  { id: "nav-open", labelKey: "open", href: "/", icon: Briefcase, keywords: ["jobs", "inbox", "home"] },
  { id: "nav-applied", labelKey: "applied", href: "/applied", icon: CheckCircle2, keywords: ["done"] },
  { id: "nav-skipped", labelKey: "skipped", href: "/skipped", icon: XCircle, keywords: ["rejected"] },
  { id: "nav-next", labelKey: "next", href: "/?action=next", icon: Star, keywords: ["priority"] },
  { id: "nav-interview", labelKey: "interview", href: "/?action=interview", icon: Users, keywords: ["call"] },
  { id: "nav-offer", labelKey: "offer", href: "/?action=offer", icon: Trophy, keywords: ["received"] },
  { id: "nav-archived", labelKey: "archived", href: "/archived", icon: Archive, keywords: ["trash", "hidden"] },
  { id: "nav-score", labelKey: "score", href: "/score", icon: Gauge, keywords: ["rescore"] },
  { id: "nav-ingest", labelKey: "ingest", href: "/ingest", icon: Download, keywords: ["fetch", "crawl"] },
  { id: "nav-agent", labelKey: "agent", href: "/agent", icon: Bot, keywords: ["discovery", "autonomous"] },
  { id: "nav-settings", labelKey: "settings", href: "/settings", icon: Settings, keywords: ["config"] },
] as const;

/** Subset of BulkMarkTarget values rendered as top-of-palette workflow
 *  actions. Order is explicit — `applied` first because it's the modal
 *  keystroke during triage. MT-177: labels resolved through `mark.<target>`. */
const MARK_TARGETS: readonly { target: BulkMarkTarget; keywords: readonly string[] }[] = [
  { target: "applied", keywords: ["apply"] },
  { target: "skipped", keywords: ["reject", "pass"] },
  { target: "next", keywords: ["follow", "later"] },
  { target: "interview", keywords: ["phone", "call"] },
  { target: "offer", keywords: ["received"] },
  { target: "rejected", keywords: ["ghosted", "declined", "no"] },
  { target: "archived", keywords: ["hide", "trash"] },
] as const;

export function CommandPalette() {
  const {
    open,
    setOpen,
    toggle,
    recent,
    pushRecent,
    selectedIds,
    rescoreSelected,
    jobsContext,
    openShortcutsHelp,
  } = useCommandPalette();
  const router = useRouter();
  const qc = useQueryClient();
  const [query, setQuery] = React.useState("");
  // MT-177: every label, group heading, placeholder, empty state, and
  // toast string flows through `next-intl` so non-EN locales render a
  // fully localised palette.
  const t = useTranslations("app.command_palette");
  const locale = useLocale() as Locale;
  const isRtl = RTL_LOCALES.has(locale);

  // Global Cmd+K / Ctrl+K toggle. `/` also opens when the user isn't already
  // typing into an input — the palette's own input then captures keystrokes.
  React.useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "k" && (e.metaKey || e.ctrlKey)) {
        e.preventDefault();
        toggle();
        return;
      }
      if (e.key === "/" && !e.metaKey && !e.ctrlKey && !e.altKey) {
        const t = e.target;
        if (t instanceof HTMLElement) {
          const tag = t.tagName;
          if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || t.isContentEditable) {
            return;
          }
        }
        // When a page-level search input is available (the Jobs toolbar),
        // focusing it is cheaper than opening the palette. Otherwise fall
        // through to opening the palette so users have *some* search UI.
        if (jobsContext?.focusSearch) {
          e.preventDefault();
          jobsContext.focusSearch();
          return;
        }
        e.preventDefault();
        setOpen(true);
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [toggle, setOpen, jobsContext]);

  const close = React.useCallback(() => {
    setOpen(false);
    setQuery("");
  }, [setOpen]);

  const actions = React.useMemo<PaletteAction[]>(() => {
    const hasSelection = selectedIds.length > 0;
    const hasJobsCtx = jobsContext != null;
    // MT-177: group keys are stable (Workflow / Filters / …); the visible
    // group heading is resolved when we render. Returning the EN form here
    // keeps the action grouping consumer (lower in the file) untouched.
    const groupWorkflow = "Workflow";
    const groupFilters = "Filters";
    const groupNavigate = "Navigate";
    const groupProcesses = "Processes";
    const groupUtility = "Utility";

    const markActions: PaletteAction[] = MARK_TARGETS.map((m) => {
      const baseLabel = t(`mark.${m.target}`);
      return {
        id: `mark-${m.target}`,
        label: hasSelection ? `${baseLabel} (${selectedIds.length})` : baseLabel,
        group: groupWorkflow,
        keywords: ["mark", "selection", "bulk", ...m.keywords],
        disabled: !hasSelection || !hasJobsCtx,
        run: () => {
          if (!jobsContext) {
            toast.error(t("toasts.open_jobs_first"));
            return;
          }
          if (selectedIds.length === 0) {
            toast.error(t("toasts.no_selection"));
            return;
          }
          jobsContext.markSelection(m.target);
        },
      };
    });

    const filterActions: PaletteAction[] = [
      {
        id: "filters-clear",
        label: t("filters.clear_all"),
        group: groupFilters,
        keywords: ["reset", "remove", "filters"],
        disabled: !hasJobsCtx,
        run: () => jobsContext?.clearFilters(),
      },
      {
        id: "toggle-remote-only",
        label: t("filters.toggle_remote"),
        group: groupFilters,
        keywords: ["remote", "wfh", "work from home"],
        disabled: !hasJobsCtx,
        run: () => jobsContext?.toggleRemoteOnly(),
      },
      {
        id: "toggle-include-archived",
        label: t("filters.toggle_archived"),
        group: groupFilters,
        keywords: ["archive", "hidden", "show"],
        disabled: !hasJobsCtx,
        run: () => jobsContext?.toggleIncludeArchived(),
      },
      {
        id: "focus-search",
        label: t("filters.focus_search"),
        group: groupFilters,
        keywords: ["search", "find", "/"],
        disabled: !hasJobsCtx,
        run: () => jobsContext?.focusSearch(),
      },
    ];

    const navActions: PaletteAction[] = NAV.map((n) => ({
      id: n.id,
      label: t(`nav.${n.labelKey}`),
      group: groupNavigate,
      keywords: n.keywords,
      run: () => router.push(n.href),
    }));

    const procActions: PaletteAction[] = [
      {
        id: "start-ingest",
        label: t("procs.start_ingest"),
        group: groupProcesses,
        keywords: ["proc", "crawl"],
        run: () => runProc("ingest", "start", qc, t as PaletteTranslator),
      },
      {
        id: "stop-ingest",
        label: t("procs.stop_ingest"),
        group: groupProcesses,
        keywords: ["proc", "halt"],
        run: () => runProc("ingest", "stop", qc, t as PaletteTranslator),
      },
      {
        id: "start-score",
        label: t("procs.start_score"),
        group: groupProcesses,
        keywords: ["proc", "rescore"],
        run: () => runProc("score", "start", qc, t as PaletteTranslator),
      },
      {
        id: "stop-score",
        label: t("procs.stop_score"),
        group: groupProcesses,
        keywords: ["proc", "halt"],
        run: () => runProc("score", "stop", qc, t as PaletteTranslator),
      },
      {
        id: "rescore-selected",
        label: t("procs.rescore_selected", { count: selectedIds.length }),
        group: groupProcesses,
        keywords: ["score", "refresh"],
        disabled: selectedIds.length === 0,
        run: () => {
          if (selectedIds.length === 0) {
            toast.error(t("toasts.no_selection"));
            return;
          }
          if (rescoreSelected) {
            rescoreSelected(selectedIds);
          } else {
            rescore(selectedIds)
              .then(() => {
                toast.success(
                  t("toasts.rescore_queued", { count: selectedIds.length }),
                );
                qc.invalidateQueries({ queryKey: ["jobs"] });
              })
              .catch((err) =>
                toast.error(
                  err instanceof Error ? err.message : t("toasts.rescore_failed"),
                ),
              );
          }
        },
      },
    ];

    const utilityActions: PaletteAction[] = [
      {
        id: "copy-url",
        label: t("utility.copy_url"),
        group: groupUtility,
        keywords: ["share", "link", "filter"],
        run: () => copyCurrentUrl(t as PaletteTranslator),
      },
      {
        id: "open-shortcuts-help",
        label: t("utility.open_shortcuts"),
        group: groupUtility,
        keywords: ["keyboard", "help", "?"],
        run: () => openShortcutsHelp(),
      },
    ];

    // Discovery-agent lifecycle actions. Each one talks directly to the
    // FastAPI route via `lib/agent/api.ts` (no `useMutation` cache
    // patching here — the Agent tab itself owns that). On success we
    // bust the `agent.status` query so any open Agent tab repaints
    // immediately.
    const groupAgent = "Agent";
    const agentActions: PaletteAction[] = [
      {
        id: "agent.open",
        label: t("agent.open"),
        group: groupAgent,
        keywords: ["jump", "navigate", "discovery"],
        run: () => router.push("/agent"),
      },
      {
        id: "agent.start",
        label: t("agent.start"),
        group: groupAgent,
        keywords: ["run", "boot", "discovery", "always", "looking", "start"],
        run: () =>
          fireAgent(
            () => startAgent("daemon"),
            qc,
            t("toasts.agent_started"),
            t("toasts.agent_failed"),
          ),
      },
      {
        id: "agent.stop",
        label: t("agent.stop"),
        group: groupAgent,
        keywords: ["halt", "kill"],
        run: () =>
          fireAgent(
            stopAgent,
            qc,
            t("toasts.agent_stopped"),
            t("toasts.agent_failed"),
          ),
      },
      {
        id: "agent.pause",
        label: t("agent.pause"),
        group: groupAgent,
        keywords: ["hold"],
        run: () =>
          fireAgent(
            pauseAgent,
            qc,
            t("toasts.agent_paused"),
            t("toasts.agent_failed"),
          ),
      },
      {
        id: "agent.resume",
        label: t("agent.resume"),
        group: groupAgent,
        keywords: ["unpause", "continue"],
        run: () =>
          fireAgent(
            resumeAgent,
            qc,
            t("toasts.agent_resumed"),
            t("toasts.agent_failed"),
          ),
      },
      {
        id: "agent.run_session",
        label: t("agent.hunt"),
        group: groupAgent,
        keywords: ["hunt", "one-shot", "burst", "quick", "once"],
        run: () =>
          fireAgent(
            () => startAgent("session"),
            qc,
            t("toasts.hunt_started"),
            t("toasts.agent_failed"),
          ),
      },
    ];

    return [
      ...markActions,
      ...filterActions,
      ...navActions,
      ...agentActions,
      ...procActions,
      ...utilityActions,
    ];
  }, [router, qc, selectedIds, rescoreSelected, jobsContext, openShortcutsHelp, t]);

  const byId = React.useMemo(() => {
    const m = new Map<string, PaletteAction>();
    for (const a of actions) m.set(a.id, a);
    return m;
  }, [actions]);

  const run = (id: string) => {
    const a = byId.get(id);
    if (!a || a.disabled) return;
    pushRecent(id);
    a.run();
    close();
  };

  const recentActions = recent
    .map((id) => byId.get(id))
    .filter((a): a is PaletteAction => a != null);

  // MT-177: stable English keys drive the action grouping; the visible
  // heading is resolved through `groups.<headingKey>` so localised
  // bundles surface translated section labels.
  const groups = [
    { key: "Workflow", headingKey: "workflow" },
    { key: "Filters", headingKey: "filters" },
    { key: "Navigate", headingKey: "navigate" },
    { key: "Agent", headingKey: "agent" },
    { key: "Processes", headingKey: "processes" },
    { key: "Utility", headingKey: "utility" },
  ] as const;

  return (
    <Dialog
      open={open}
      onOpenChange={(v) => {
        setOpen(v);
        if (!v) setQuery("");
      }}
    >
      <DialogContent
        showCloseButton={false}
        className="top-[20%] translate-y-0 overflow-hidden p-0 sm:max-w-xl"
        dir={isRtl ? "rtl" : "ltr"}
      >
        <DialogHeader className="sr-only">
          <DialogTitle>{t("title")}</DialogTitle>
          <DialogDescription>{t("description")}</DialogDescription>
        </DialogHeader>
        <Command label={t("title")} className="flex flex-col">
          <div className="flex items-center gap-2 border-b border-border px-3">
            <Search className="size-4 text-muted-foreground" />
            <Command.Input
              value={query}
              onValueChange={setQuery}
              placeholder={t("placeholder")}
              className="h-11 w-full bg-transparent text-sm outline-none placeholder:text-muted-foreground"
            />
            <kbd className="hidden rounded border border-border bg-muted px-1.5 text-[10px] font-medium text-muted-foreground sm:inline-block">
              Esc
            </kbd>
          </div>
          <Command.List className="max-h-96 overflow-y-auto p-1">
            <Command.Empty className="py-6 text-center text-sm text-muted-foreground">
              {t("empty_state")}
            </Command.Empty>

            {recentActions.length > 0 && !query && (
              <Command.Group
                heading={t("groups.recent")}
                className="[&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:py-1.5 [&_[cmdk-group-heading]]:text-[10px] [&_[cmdk-group-heading]]:font-medium [&_[cmdk-group-heading]]:uppercase [&_[cmdk-group-heading]]:text-muted-foreground"
              >
                {recentActions.map((a) => (
                  <PaletteItem
                    key={`recent-${a.id}`}
                    value={`recent-${a.id} ${a.label} ${(a.keywords ?? []).join(" ")}`}
                    label={a.label}
                    disabled={a.disabled}
                    icon={<Clock className="size-4 text-muted-foreground" />}
                    onSelect={() => run(a.id)}
                  />
                ))}
              </Command.Group>
            )}

            {groups.map(({ key, headingKey }) => {
              const items = actions.filter((a) => a.group === key);
              if (items.length === 0) return null;
              return (
                <Command.Group
                  key={key}
                  heading={t(`groups.${headingKey}`)}
                  className="[&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:py-1.5 [&_[cmdk-group-heading]]:text-[10px] [&_[cmdk-group-heading]]:font-medium [&_[cmdk-group-heading]]:uppercase [&_[cmdk-group-heading]]:text-muted-foreground"
                >
                  {items.map((a) => (
                    <PaletteItem
                      key={a.id}
                      value={`${a.id} ${a.label} ${(a.keywords ?? []).join(" ")}`}
                      label={a.label}
                      disabled={a.disabled}
                      icon={iconFor(a.id)}
                      onSelect={() => run(a.id)}
                    />
                  ))}
                </Command.Group>
              );
            })}
          </Command.List>
        </Command>
      </DialogContent>
    </Dialog>
  );
}

function PaletteItem({
  value,
  label,
  icon,
  disabled,
  onSelect,
}: {
  value: string;
  label: string;
  icon: React.ReactNode;
  disabled?: boolean;
  onSelect: () => void;
}) {
  return (
    <Command.Item
      value={value}
      onSelect={onSelect}
      disabled={disabled}
      className={cn(
        "flex cursor-default select-none items-center gap-2 rounded-md px-2 py-1.5 text-sm outline-none",
        "data-[selected=true]:bg-accent data-[selected=true]:text-accent-foreground",
        "aria-disabled:pointer-events-none aria-disabled:opacity-50",
      )}
    >
      {icon}
      <span className="flex-1 truncate">{label}</span>
    </Command.Item>
  );
}

/* MT-177: helpers accept the active translator function so toast strings
 * pick up the active locale. The translator type matches what
 * `useTranslations` returns inside the namespace; ``values`` is widened
 * to ``unknown`` because next-intl's generic emits that signature and
 * forcing a tighter type fights the upstream library. */
type PaletteTranslator = (
  key: string,
  values?: Record<string, unknown>,
) => string;

function runProc(
  name: "ingest" | "score",
  action: "start" | "stop",
  qc: ReturnType<typeof useQueryClient>,
  t: PaletteTranslator,
) {
  procAction(name, action)
    .then(() => {
      toast.success(
        action === "start"
          ? t("toasts.proc_started", { name })
          : t("toasts.proc_stopped", { name }),
      );
      qc.invalidateQueries({ queryKey: ["proc", name] });
      qc.invalidateQueries({ queryKey: ["procs"] });
    })
    .catch((err) =>
      toast.error(
        err instanceof Error
          ? err.message
          : t("toasts.proc_failed", { action, name }),
      ),
    );
}

/** Run an agent lifecycle call from the command palette and surface a
 *  toast on either side. Always invalidates `agent.status` so any open
 *  Agent tab refetches against the new state. */
function fireAgent(
  call: () => Promise<unknown>,
  qc: ReturnType<typeof useQueryClient>,
  successMsg: string,
  errorMsg: string,
): void {
  call()
    .then(() => {
      toast.success(successMsg);
      qc.invalidateQueries({ queryKey: ["agent", "status"] });
    })
    .catch((err) =>
      toast.error(err instanceof Error ? err.message : errorMsg),
    );
}

async function copyCurrentUrl(t: PaletteTranslator): Promise<void> {
  if (typeof window === "undefined") return;
  const url = window.location.href;
  try {
    await navigator.clipboard.writeText(url);
    toast.success(t("toasts.url_copied"));
  } catch (err) {
    toast.error(err instanceof Error ? err.message : t("toasts.copy_failed"));
  }
}

function iconFor(id: string): React.ReactNode {
  if (id.startsWith("mark-archived"))
    return <Archive className="size-4 text-muted-foreground" />;
  if (id.startsWith("mark-applied"))
    return <CheckCircle2 className="size-4 text-muted-foreground" />;
  if (id.startsWith("mark-skipped"))
    return <XCircle className="size-4 text-muted-foreground" />;
  if (id.startsWith("mark-next"))
    return <Star className="size-4 text-muted-foreground" />;
  if (id.startsWith("mark-interview"))
    return <Users className="size-4 text-muted-foreground" />;
  if (id.startsWith("mark-offer"))
    return <Trophy className="size-4 text-muted-foreground" />;
  if (id.startsWith("mark-rejected"))
    return <Ban className="size-4 text-muted-foreground" />;
  if (id === "filters-clear")
    return <Eraser className="size-4 text-muted-foreground" />;
  if (id.startsWith("toggle-"))
    return <Filter className="size-4 text-muted-foreground" />;
  if (id === "focus-search")
    return <Search className="size-4 text-muted-foreground" />;
  const nav = NAV.find((n) => n.id === id);
  if (nav) {
    const Icon = nav.icon;
    return <Icon className="size-4 text-muted-foreground" />;
  }
  if (id === "rescore-selected")
    return <RefreshCw className="size-4 text-muted-foreground" />;
  if (id.endsWith("-ingest") && id.startsWith("start"))
    return <Play className="size-4 text-muted-foreground" />;
  if (id.endsWith("-ingest") && id.startsWith("stop"))
    return <Square className="size-4 text-muted-foreground" />;
  if (id.endsWith("-score") && id.startsWith("start"))
    return <Play className="size-4 text-muted-foreground" />;
  if (id.endsWith("-score") && id.startsWith("stop"))
    return <Square className="size-4 text-muted-foreground" />;
  if (id === "copy-url")
    return <Link2 className="size-4 text-muted-foreground" />;
  if (id === "open-shortcuts-help")
    return <Keyboard className="size-4 text-muted-foreground" />;
  if (id === "agent.open")
    return <Bot className="size-4 text-muted-foreground" />;
  if (id === "agent.start")
    return <Play className="size-4 text-muted-foreground" />;
  if (id === "agent.stop")
    return <Square className="size-4 text-muted-foreground" />;
  if (id === "agent.pause")
    return <Pause className="size-4 text-muted-foreground" />;
  if (id === "agent.resume")
    return <RefreshCw className="size-4 text-muted-foreground" />;
  if (id === "agent.run_session")
    return <Zap className="size-4 text-muted-foreground" />;
  return <HelpCircle className="size-4 text-muted-foreground" />;
}
