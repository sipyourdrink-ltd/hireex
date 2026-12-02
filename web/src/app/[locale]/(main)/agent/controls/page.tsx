/* Lifecycle controls for the discovery agent.
 *
 *  Mode selector is a two-radio group (Always looking / Hunt when I say)
 *  that maps 1:1 to the backend `AgentMode` enum (`daemon` / `session`).
 *  Every visible label resolves through `@/lib/agent-ui-strings` — no
 *  inline copy. The backend endpoint paths and mode-string wire values
 *  are untouched.
 *
 *  Buttons call `useAgentMutations` (start/stop/pause/resume/runSession)
 *  with optimistic updates baked into the mutation hooks. The one-off
 *  Hunt-now form (ticket T-502 §4) replaces the legacy modal dialog so
 *  durations + job caps can be set inline; raw budget fields collapse
 *  behind a "More settings" toggle.
 *
 *  MT-334: every mutation control respects ``engine_room_writes``. Nerd
 *  Pack subscribers (paid look-but-don't-touch) see the live status,
 *  same chrome, but Start / Stop / Pause / Resume / Hunt-now are
 *  rendered disabled with a HoverCard explainer. The API enforces the
 *  same boundary on /agent/start + /agent/stop so a curl bypass still
 *  403s. Aligns with the MT-332 settings pattern. */
"use client";

import { Pause, Play, RefreshCw, Square, Zap } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { CollapsibleAdvanced } from "@/components/ui/collapsible-advanced";
import {
  HoverCard,
  HoverCardContent,
  HoverCardTrigger,
} from "@/components/ui/hover-card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { useAgentMutations } from "@/hooks/agent/useAgentMutations";
import { useAgentStatus } from "@/hooks/agent/useAgentStatus";
import {
  BUTTON_LABELS,
  CONTROLS_COPY,
  HUNT_DURATION_PRESETS,
  HUNT_JOB_PRESETS,
  MODE_DESCRIPTIONS,
  MODE_LABELS,
} from "@/lib/agent-ui-strings";
import type { AgentMode, SessionRunBudget } from "@/lib/agent/types";
import { useEntitlement } from "@/lib/entitlements";
import { cn } from "@/lib/utils";

const READ_ONLY_HINT = "Read-only — admins only.";

/** Wrap a disabled lifecycle button with a HoverCard explainer. The
 *  HoverCardTrigger needs a focusable element for keyboard reveal; the
 *  child Button already disables itself, and we render a span around it
 *  so the pointer-target survives ``disabled``-eats-events. */
function ReadOnlyButtonHover({
  children,
}: {
  children: ReactNode;
}): React.ReactElement {
  return (
    <HoverCard openDelay={120} closeDelay={80}>
      <HoverCardTrigger asChild>
        <span className="inline-flex">{children}</span>
      </HoverCardTrigger>
      <HoverCardContent
        side="top"
        align="start"
        className="w-auto px-3 py-2 text-xs"
      >
        {READ_ONLY_HINT}
      </HoverCardContent>
    </HoverCard>
  );
}

function readNumber(value: string | undefined): number | undefined {
  if (!value || value.trim() === "") return undefined;
  const n = Number(value);
  return Number.isFinite(n) && n > 0 ? Math.floor(n) : undefined;
}

/** True when the keyboard event originated from an editable element. */
function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  if (target.isContentEditable) return true;
  return false;
}

export default function AgentControlsPage() {
  const { data: status } = useAgentStatus();
  const { start, stop, pause, resume, runSession } = useAgentMutations();
  // MT-334: Nerd Pack subscribers see the surface but cannot mutate.
  // ``canWrite === false`` for every non-admin viewer (the gate is
  // admin-only by definition; ``engine_room_writes`` is the named
  // predicate so future reviewers spot the write boundary).
  const canWrite = useEntitlement("engine_room_writes");
  const readOnly = !canWrite;
  const [mode, setMode] = useState<AgentMode>("daemon");
  const [durationSec, setDurationSec] = useState<number>(
    HUNT_DURATION_PRESETS[1].wallSeconds,
  );
  const [jobsPreset, setJobsPreset] = useState<number>(
    HUNT_JOB_PRESETS[1].jobsMax,
  );
  const [tokensOverride, setTokensOverride] = useState<string>("");
  const [httpOverride, setHttpOverride] = useState<string>("");
  const huntBtnRef = useRef<HTMLButtonElement | null>(null);

  const running = Boolean(status?.running);
  const paused = Boolean(status?.paused);
  const canStart = !running;
  const canStop = running;
  const canPause = running && !paused && status?.mode === "daemon";
  const canResume = running && paused;
  const canRunSession = !running;

  function withErrorToast(promise: Promise<unknown>, label: string): void {
    promise.catch((err) => {
      toast.error(err instanceof Error ? err.message : `${label} failed`);
    });
  }

  function onStart(): void {
    withErrorToast(start.mutateAsync({ mode }), "Start");
  }

  function onStop(): void {
    withErrorToast(stop.mutateAsync(), "Stop");
  }

  function onPause(): void {
    withErrorToast(pause.mutateAsync(), "Pause");
  }

  function onResume(): void {
    withErrorToast(resume.mutateAsync(), "Resume");
  }

  function runHuntNow(): void {
    if (!canRunSession) return;
    // MT-334: read-only viewers reach this via the `h` shortcut. Bail
    // before mutating; the API would 403 anyway, but we'd rather not
    // emit a toast for a button the user can see is disabled.
    if (readOnly) return;
    const jobsRow = HUNT_JOB_PRESETS.find((p) => p.jobsMax === jobsPreset);
    const tokens = readNumber(tokensOverride);
    const httpOver = readNumber(httpOverride);
    const budget: SessionRunBudget = {
      wall_seconds: durationSec,
      tokens,
      http_calls: httpOver ?? jobsRow?.httpCalls,
    };
    runSession.mutate(budget, {
      onSuccess: (resp) => {
        toast.success(`Hunt started (run ${resp.run_id.slice(0, 8)})`);
      },
      onError: (err) => {
        toast.error(err instanceof Error ? err.message : "Hunt failed");
      },
    });
  }

  // Keep the radio group in sync with whatever mode the agent is
  // actually running under; once it stops, the user is free to switch
  // back to their preferred default.
  useEffect(() => {
    if (status?.running && status.mode && status.mode !== mode) {
      setMode(status.mode);
    }
    // Intentionally do not depend on `mode` — we only sync *from* the
    // server when a run is active.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status?.running, status?.mode]);

  // `h` on the controls page forwards the current form state as budget
  // overrides. The `AgentShortcuts` island at the layout level yields
  // to us while the route is `/agent/controls`, so we never double-fire.
  // Guarded against editable focus + modifier keys so it doesn't
  // collide with typing.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.metaKey || event.ctrlKey || event.altKey || event.shiftKey)
        return;
      if (event.key !== "h" && event.key !== "H") return;
      if (isEditableTarget(event.target)) return;
      event.preventDefault();
      huntBtnRef.current?.focus();
      runHuntNow();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
    // runHuntNow reads the latest state at call time from the deps.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [durationSec, jobsPreset, tokensOverride, httpOverride, canRunSession]);

  const primaryLabel =
    mode === "daemon" ? BUTTON_LABELS.start_daemon : BUTTON_LABELS.start_session;
  const stopLabel = BUTTON_LABELS.stop_daemon;

  // MT-334: each lifecycle button is rendered as ``disabled`` for read-
  // only viewers; we still drape a HoverCard over it so the user knows
  // *why* it is locked rather than guessing the agent state.
  function maybeWrap(node: React.ReactElement): React.ReactElement {
    return readOnly ? <ReadOnlyButtonHover>{node}</ReadOnlyButtonHover> : node;
  }

  return (
    <div className="grid gap-4">
      {readOnly ? (
        <div
          role="status"
          className="rounded border border-blue-400/40 bg-blue-50 px-3 py-2 text-xs text-blue-900 dark:border-blue-700/40 dark:bg-blue-950/40 dark:text-blue-200"
        >
          Nerd Pack view: lifecycle is read-only. Admins drive Start /
          Stop / Hunt; we surface the live status so the rest of the
          team can follow along. Drop questions in #engine-room.
        </div>
      ) : null}
      <Card className="gap-3 py-4">
        <CardHeader className="px-5">
          <CardTitle className="flex flex-wrap items-center gap-2">
            {CONTROLS_COPY.modeGroupLabel}
            <Badge variant={running ? "default" : "outline"}>
              {running ? (paused ? "paused" : "running") : "idle"}
            </Badge>
            {status?.mode && (
              <Badge variant="outline" className="text-[10px]">
                {MODE_LABELS[status.mode]}
              </Badge>
            )}
          </CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-4 px-5">
          <p className="text-xs text-muted-foreground">
            {CONTROLS_COPY.modeGroupHint}
          </p>
          <RadioGroup
            value={mode}
            onValueChange={(v) => setMode(v as AgentMode)}
            className="gap-3"
            aria-label={CONTROLS_COPY.modeGroupLabel}
          >
            {(["daemon", "session"] as const).map((m) => {
              const active = mode === m;
              const inputId = `agent-mode-${m}`;
              return (
                <label
                  key={m}
                  htmlFor={inputId}
                  className={cn(
                    "flex cursor-pointer items-start gap-3 rounded-md border p-3 transition-colors",
                    active
                      ? "border-foreground/40 bg-muted/40"
                      : "border-border hover:bg-muted/20",
                    (running || readOnly) && "cursor-not-allowed opacity-60",
                  )}
                >
                  <RadioGroupItem
                    id={inputId}
                    value={m}
                    disabled={running || readOnly}
                    className="mt-0.5"
                  />
                  <div className="flex flex-col gap-0.5">
                    <span className="text-sm font-medium text-foreground">
                      {MODE_LABELS[m]}
                    </span>
                    <span className="text-xs text-muted-foreground">
                      {MODE_DESCRIPTIONS[m]}
                    </span>
                  </div>
                </label>
              );
            })}
          </RadioGroup>
          <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap">
            {maybeWrap(
              <Button
                onClick={onStart}
                disabled={readOnly || !canStart || start.isPending}
                className="h-12 w-full sm:h-auto sm:w-auto"
              >
                <Play className="size-3 fill-current" />
                {primaryLabel}
              </Button>,
            )}
            {maybeWrap(
              <Button
                variant="outline"
                onClick={onStop}
                disabled={readOnly || !canStop || stop.isPending}
                className="h-12 w-full sm:h-auto sm:w-auto"
              >
                <Square className="size-3 fill-current" />
                {stopLabel}
              </Button>,
            )}
            {maybeWrap(
              <Button
                variant="outline"
                onClick={onPause}
                disabled={readOnly || !canPause || pause.isPending}
                className="h-12 w-full sm:h-auto sm:w-auto"
              >
                <Pause className="size-3 fill-current" />
                {BUTTON_LABELS.pause}
              </Button>,
            )}
            {maybeWrap(
              <Button
                variant="outline"
                onClick={onResume}
                disabled={readOnly || !canResume || resume.isPending}
                className="h-12 w-full sm:h-auto sm:w-auto"
              >
                <RefreshCw className="size-3" />
                {BUTTON_LABELS.resume}
              </Button>,
            )}
          </div>
        </CardContent>
      </Card>

      <Card className="gap-3 py-4">
        <CardHeader className="px-5">
          <CardTitle className="flex items-center gap-2">
            {CONTROLS_COPY.huntNowTitle}
            <Zap className="size-4 text-muted-foreground" />
          </CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-4 px-5 text-sm">
          <p className="text-xs text-muted-foreground">
            {CONTROLS_COPY.huntNowHint}
          </p>
          <fieldset className="flex flex-col gap-2">
            <legend className="text-xs font-medium text-foreground">
              {CONTROLS_COPY.huntDurationLabel}
            </legend>
            <div className="flex flex-wrap gap-2">
              {HUNT_DURATION_PRESETS.map((preset) => {
                const active = durationSec === preset.wallSeconds;
                return (
                  <Button
                    key={preset.label}
                    type="button"
                    variant={active ? "default" : "outline"}
                    size="sm"
                    onClick={() => setDurationSec(preset.wallSeconds)}
                    aria-pressed={active}
                  >
                    {preset.label}
                  </Button>
                );
              })}
            </div>
          </fieldset>
          <fieldset className="flex flex-col gap-2">
            <legend className="text-xs font-medium text-foreground">
              {CONTROLS_COPY.huntJobsLabel}
            </legend>
            <div className="flex flex-wrap gap-2">
              {HUNT_JOB_PRESETS.map((preset) => {
                const active = jobsPreset === preset.jobsMax;
                return (
                  <Button
                    key={preset.label}
                    type="button"
                    variant={active ? "default" : "outline"}
                    size="sm"
                    onClick={() => setJobsPreset(preset.jobsMax)}
                    aria-pressed={active}
                  >
                    {preset.label}
                  </Button>
                );
              })}
            </div>
          </fieldset>
          <CollapsibleAdvanced
            title={CONTROLS_COPY.moreSettingsToggle}
            storageKey="agent.controls.more-settings"
          >
            <div className="grid gap-3 rounded-md border bg-muted/20 p-3 sm:grid-cols-2">
              <p className="col-span-full text-xs text-muted-foreground">
                {CONTROLS_COPY.moreSettingsHint}
              </p>
              <div className="grid gap-1">
                <Label htmlFor="tokens">{CONTROLS_COPY.tokensLabel}</Label>
                <Input
                  id="tokens"
                  name="tokens"
                  type="number"
                  min={1}
                  placeholder="5000"
                  inputMode="numeric"
                  value={tokensOverride}
                  onChange={(e) => setTokensOverride(e.target.value)}
                />
              </div>
              <div className="grid gap-1">
                <Label htmlFor="http_calls">{CONTROLS_COPY.httpLabel}</Label>
                <Input
                  id="http_calls"
                  name="http_calls"
                  type="number"
                  min={1}
                  placeholder="500"
                  inputMode="numeric"
                  value={httpOverride}
                  onChange={(e) => setHttpOverride(e.target.value)}
                />
              </div>
            </div>
          </CollapsibleAdvanced>
          <div className="flex">
            {maybeWrap(
              <Button
                ref={huntBtnRef}
                onClick={runHuntNow}
                disabled={readOnly || !canRunSession || runSession.isPending}
                className="h-12 w-full sm:ml-auto sm:h-auto sm:w-auto"
                aria-keyshortcuts="h"
              >
                <Zap className="size-3" />
                {BUTTON_LABELS.start_session}
              </Button>,
            )}
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
