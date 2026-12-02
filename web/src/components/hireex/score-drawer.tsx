"use client";

/**
 * ScoreDrawer — "Why we surfaced this" panel.
 *
 * Two physical primitives, one shared body:
 *   - ``<sm`` — vaul ``<Drawer side="bottom">`` (MT-103 / MT-343)
 *     with native swipe-to-dismiss and drag-handle indicator. The
 *     Apple-canonical mobile bottom-sheet pattern.
 *   - ``sm+`` — Radix ``<Sheet side="right">`` capped at 560 px,
 *     identical to the desktop legacy.
 *
 * Body, top → bottom (post MT-310 / MT-311 / MT-312 / MT-314):
 *   1. TierRing + tagline + warm subline (Nerd Pack: 5-axis grid).
 *   2. "How to pitch yourself" — tailoring hint with a clipboard
 *      copy button.
 *   3. "Why we surfaced this" — one-sentence agent voice
 *      (``reasoning_summary`` when available, falls back to the
 *      first sentence of ``reasoning``).
 *   4. "What we matched" — CV ↔ JD evidence pairs (MT-318) when
 *      ``match_evidence`` is non-empty.
 *   5. Sticky CTA row: primary "Apply on company site" + ghost
 *      "Mark applied".
 *   6. Sticky action bar: Skip + ⋯ overflow (MT-304).
 *
 * Rejected rows (``score <= 0``) bypass the body entirely and render
 * the polite "Filtered for you, not by you." empty-state with a
 * reduced action set (MT-317).
 *
 * Keyboard: the drawer owns ``a / s / n / i / o / r / e / b`` while
 * open so the page-level table-nav hook can step back (MT-101). j /
 * k / Esc forward to ``onNext`` / ``onPrev`` / close.
 *
 * Trust boundary: ``reasoning`` is always rendered as a React text
 * node — never via ``dangerouslySetInnerHTML`` (MT-104 / MT-126).
 */

import * as React from "react";
import {
  Clipboard,
  ChevronUp,
  ChevronDown,
  ExternalLink,
  Lock,
  MoreHorizontal,
} from "lucide-react";
import { toast } from "sonner";

import { cn } from "@/lib/utils";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import {
  Drawer,
  DrawerContent,
  DrawerDescription,
  DrawerHeader,
  DrawerTitle,
} from "@/components/ui/drawer";
import { Button } from "@/components/ui/button";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { TierRing, tierForScore, type TierKey } from "./tier-ring";
import { useMediaQuery } from "@/hooks/use-media-query";
import { useEntitlement } from "@/lib/entitlements";
import { track } from "@/lib/analytics";
import { NerdPackChip } from "@/components/upsell/nerd-pack-chip";

/** MT-318 — Optional structured CV ↔ JD evidence emitted by the
 *  scorer. ``null`` on legacy rows; the drawer hides the block when
 *  ``matched`` is empty. */
export interface MatchEvidence {
  matched: string[];
  missing: string[];
  bonus?: string[];
}

export interface ScoreDrawerRow {
  id: string;
  company: string;
  title: string;
  location: string;
  postedRelative: string;
  url: string;
  score: number;
  axes: {
    role_fit: number;
    stack_match: number;
    ai_depth: number;
    salary_potential: number;
    growth: number;
  };
  /** Plain-text reasoning. Sanitised on write
   *  (``core/scoring/sanitisation.strip_html``) — the drawer renders
   *  via React's text-node escaping, never ``dangerouslySetInnerHTML``
   *  (MT-104 / MT-126). */
  reasoning: string;
  /** MT-311 — One-sentence summary the scorer emits alongside the
   *  full ``reasoning``. Falls back to the first sentence of
   *  ``reasoning`` when null. */
  reasoningSummary?: string | null;
  tailoringHint: string;
  /** MT-318 — CV ↔ JD evidence pairs. Optional for back-compat. */
  matchEvidence?: MatchEvidence | null;
  /** MT-317 — Backend-supplied dealbreaker reason for rejected rows. */
  dealbreakerReason?:
    | "visa"
    | "location"
    | "comp_floor"
    | "il_only"
    | "other"
    | null;
  status:
    | "new"
    | "applied"
    | "skipped"
    | "queued"
    | "interview"
    | "offer"
    | "rejected"
    | "archived"
    | "blocked";
}

export type DrawerAction =
  | "applied"
  | "skip"
  | "queue"
  | "interview"
  | "offer"
  | "rejected"
  | "archive"
  | "block";

/** MT-304 — Two primary actions; everything else lives in overflow.
 *  Skip stays primary on /triage because the regular user dismisses
 *  far more rows than they apply to. */
const PRIMARY_ACTIONS: ReadonlyArray<{
  key: string;
  action: DrawerAction;
  label: string;
}> = [{ key: "s", action: "skip", label: "Skip" }];

const OVERFLOW_ACTIONS: ReadonlyArray<{
  key: string;
  action: DrawerAction;
  label: string;
  destructive?: boolean;
}> = [
  { key: "n", action: "queue", label: "Save for later" },
  { key: "i", action: "interview", label: "Mark interview" },
  { key: "o", action: "offer", label: "Mark offer" },
  { key: "r", action: "rejected", label: "Mark rejected" },
  { key: "e", action: "archive", label: "Archive" },
  { key: "b", action: "block", label: "Block company", destructive: true },
];

/** Reduced action set for rejected (dealbreaker) rows — only Skip /
 *  Archive / Block survive. */
const REJECTED_OVERFLOW: ReadonlyArray<{
  key: string;
  action: DrawerAction;
  label: string;
  destructive?: boolean;
}> = [
  { key: "e", action: "archive", label: "Archive" },
  { key: "b", action: "block", label: "Block company", destructive: true },
];

const AXIS_LABELS: Record<keyof ScoreDrawerRow["axes"], string> = {
  role_fit: "Role fit",
  stack_match: "Stack match",
  ai_depth: "AI depth",
  salary_potential: "Salary",
  growth: "Growth",
};

/** Map every shortcut letter (a/s/n/i/o/r/e/b) to its DrawerAction.
 *  Used by the in-drawer keyboard handler so the kbd legend and the
 *  action bar agree on a single source of truth (MT-101). */
const SHORTCUT_TO_ACTION: Record<string, DrawerAction> = {
  a: "applied",
  s: "skip",
  n: "queue",
  i: "interview",
  o: "offer",
  r: "rejected",
  e: "archive",
  b: "block",
};

export interface ScoreDrawerProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  row: ScoreDrawerRow | null;
  onAction: (action: DrawerAction, rowId: string) => void;
  onNext: () => void;
  onPrev: () => void;
  /** Called after the primary "Apply on company site" CTA opens the
   *  JD in a new tab. The page client uses this to schedule the
   *  optimistic "applied" mark (MT-314). */
  onApplyOnSite?: (rowId: string) => void;
}

/** MT-315 — Tagline keyed to the score band. Warm honesty over faint
 *  praise: the 55-69 band is "Long shot — but pitch it." rather than
 *  "Worth a look." */
function fitTagline(score: number): string {
  if (score >= 85) return "Strong match.";
  if (score >= 70) return "Solid match.";
  if (score >= 55) return "Long shot — but pitch it.";
  return "Reach role — apply only if you love it.";
}

/** MT-313 / MT-315 — Warm subline. No raw "Fit N/100" leak; the
 *  tone changes per band so each tagline has a follow-on. */
function fitSubline(score: number): string {
  if (score >= 85) return "Apply today — your stack and seniority line up.";
  if (score >= 70) return "Strong fit on the things that matter most.";
  if (score >= 55)
    return "We saw a few signals. Lead with the one in How below.";
  return "We surfaced it for the company, not the JD fit.";
}

/** Strip HTML and clip to one sentence. Mirrors the helper in
 *  tier-ring-hover-summary so the fallback shape is consistent. */
function firstSentence(raw: string, maxChars = 160): string {
  const stripped = raw
    .replace(/<[^>]*>/g, "")
    .replace(/&nbsp;/g, " ")
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/\s+/g, " ")
    .trim();
  if (!stripped) return "";
  const m = stripped.match(/^[^.!?]+[.!?](?=\s|$)/);
  const s = (m?.[0] ?? stripped).trim();
  if (s.length <= maxChars) return s;
  return s.slice(0, maxChars - 1).trimEnd() + "…";
}

/** MT-317 — Specific dealbreaker copy keyed to the backend reason. */
const DEALBREAKER_COPY: Record<NonNullable<ScoreDrawerRow["dealbreakerReason"]>, string> = {
  visa: "This role does not sponsor work visas in your target countries.",
  location: "On-site only — outside your declared locations.",
  comp_floor: "Listed comp is below your declared floor.",
  il_only: "Israel-only — outside your declared locations.",
  other:
    "We don't surface this listing because the JD has a policy that conflicts with your profile.",
};

const DEALBREAKER_FALLBACK =
  "We don't surface this listing because the JD has a policy that conflicts with your profile (visa, location, comp floor).";

/** Rejected when the platform pre-filtered the row out for a hard cap
 *  (visa / location / comp). MT-555: the persisted enum is the source
 *  of truth — the legacy ``score <= 0`` heuristic was unreachable
 *  because every axis is clamped to ``[1, 99]`` upstream. A row with a
 *  real ``dealbreaker_reason`` always lights up the polite empty-state
 *  regardless of its arithmetic score. */
function isDealbreaker(row: ScoreDrawerRow): boolean {
  return row.dealbreakerReason != null;
}

/** Compose evidence: prefer the explicit ``matchEvidence`` payload but
 *  treat empty arrays as "nothing to show" so the block hides. */
function hasMatchEvidence(row: ScoreDrawerRow): boolean {
  const ev = row.matchEvidence;
  if (!ev) return false;
  if (!Array.isArray(ev.matched)) return false;
  return ev.matched.length > 0 || ev.missing.length > 0;
}

export function ScoreDrawer({
  open,
  onOpenChange,
  row,
  onAction,
  onNext,
  onPrev,
  onApplyOnSite,
}: ScoreDrawerProps): React.ReactElement | null {
  // MT-103 / MT-343 — bottom sheet on phones, side sheet on desktop.
  const isDesktop = useMediaQuery("(min-width: 640px)");

  // MT-100 — when ``row`` is null the page client either never opened
  // the drawer or just yanked the active row from the cache. Returning
  // null collapses the "ghost row" symptom.
  if (!row) return null;

  if (isDesktop) {
    return (
      <Sheet open={open} onOpenChange={onOpenChange}>
        <SheetContent
          side="right"
          className="flex w-full flex-col gap-0 p-0 sm:max-w-[560px]"
        >
          <SheetHeader className="sr-only">
            <SheetTitle>{row.title}</SheetTitle>
            <SheetDescription>
              Drawer for {row.title} at {row.company}.
            </SheetDescription>
          </SheetHeader>
          <DrawerBody
            row={row}
            open={open}
            onClose={() => onOpenChange(false)}
            onAction={onAction}
            onNext={onNext}
            onPrev={onPrev}
            onApplyOnSite={onApplyOnSite}
            asMobile={false}
          />
        </SheetContent>
      </Sheet>
    );
  }

  return (
    <Drawer open={open} onOpenChange={onOpenChange}>
      <DrawerContent className="data-[vaul-drawer-direction=bottom]:max-h-[92vh] data-[vaul-drawer-direction=bottom]:rounded-t-2xl">
        <DrawerHeader className="sr-only">
          <DrawerTitle>{row.title}</DrawerTitle>
          <DrawerDescription>
            Drawer for {row.title} at {row.company}.
          </DrawerDescription>
        </DrawerHeader>
        <DrawerBody
          row={row}
          open={open}
          onClose={() => onOpenChange(false)}
          onAction={onAction}
          onNext={onNext}
          onPrev={onPrev}
          onApplyOnSite={onApplyOnSite}
          asMobile
        />
      </DrawerContent>
    </Drawer>
  );
}

interface DrawerBodyProps {
  row: ScoreDrawerRow;
  open: boolean;
  onClose: () => void;
  onAction: (action: DrawerAction, rowId: string) => void;
  onNext: () => void;
  onPrev: () => void;
  onApplyOnSite?: (rowId: string) => void;
  asMobile: boolean;
}

/** Shared body — same component renders inside the desktop side sheet
 *  and the mobile vaul bottom sheet. */
function DrawerBody({
  row,
  open,
  onClose,
  onAction,
  onNext,
  onPrev,
  onApplyOnSite,
  asMobile,
}: DrawerBodyProps): React.ReactElement {
  const showAxes = useEntitlement("nerd_pack");
  const tier = tierForScore(row.score);
  const dealbreaker = isDealbreaker(row);

  // MT-101 — keyboard handler scoped to the drawer. Letters fire
  // onAction for the active row; j/k forward to onNext/onPrev; Esc
  // closes. We add the listener only when ``open`` so closed-state
  // keystrokes still flow through the table-nav hook.
  React.useEffect(() => {
    if (!open) return;
    const handler = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return;
      const target = e.target as HTMLElement | null;
      if (target) {
        const tag = target.tagName;
        if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
        if (target.isContentEditable) return;
      }
      const key = e.key;
      if (key === "Escape") {
        e.preventDefault();
        onClose();
        return;
      }
      if (key === "j" || key === "ArrowDown") {
        e.preventDefault();
        onNext();
        return;
      }
      if (key === "k" || key === "ArrowUp") {
        e.preventDefault();
        onPrev();
        return;
      }
      const lower = key.toLowerCase();
      const action = SHORTCUT_TO_ACTION[lower];
      if (!action) return;
      // Rejected rows expose only Skip / Archive / Block.
      if (
        dealbreaker &&
        action !== "skip" &&
        action !== "archive" &&
        action !== "block"
      ) {
        return;
      }
      e.preventDefault();
      onAction(action, row.id);
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [open, dealbreaker, onAction, onClose, onNext, onPrev, row.id]);

  const copyHint = async () => {
    try {
      await navigator.clipboard.writeText(row.tailoringHint);
      toast.success("Tailoring hint copied");
    } catch {
      toast.error("Couldn't copy — clipboard API blocked");
    }
  };

  return (
    <>
      {/* Header — minimal on mobile so the drag handle stays the
          primary dismiss affordance; desktop keeps the chevron pair. */}
      <div
        className={cn(
          "flex items-center justify-between gap-2 border-b border-border px-4 pb-3",
          asMobile ? "pt-2" : "pt-5 pr-14 sm:px-6 sm:pt-6",
        )}
      >
        <div className="min-w-0 flex-1 truncate font-mono text-[10px] uppercase tracking-[0.14em] text-muted-foreground">
          {row.company}
          {row.location ? ` · ${row.location}` : ""}
          {row.postedRelative ? ` · ${row.postedRelative}` : ""}
        </div>
        {!asMobile ? (
          <div className="flex shrink-0 items-center gap-1">
            <Button
              variant="ghost"
              size="icon"
              aria-label="Previous row (k)"
              onClick={onPrev}
              className="size-9"
            >
              <ChevronUp className="size-4" />
            </Button>
            <Button
              variant="ghost"
              size="icon"
              aria-label="Next row (j)"
              onClick={onNext}
              className="size-9"
            >
              <ChevronDown className="size-4" />
            </Button>
          </div>
        ) : null}
      </div>

      <div className="px-4 pt-3 sm:px-6">
        <h2 className="flex items-baseline gap-2 font-display text-[1.6rem] font-normal leading-[1.05] tracking-tight sm:text-[2.4rem]">
          <span className="min-w-0 break-words">{row.title}</span>
        </h2>
      </div>

      <div className="flex-1 space-y-5 overflow-y-auto px-4 py-4 sm:px-6 sm:py-5">
        {dealbreaker ? (
          <DealbreakerEmpty row={row} />
        ) : (
          <>
            <RingRow row={row} tier={tier} showAxes={showAxes} />
            <PitchSection
              hint={row.tailoringHint}
              onCopy={copyHint}
            />
            <ReasoningSection row={row} />
            {hasMatchEvidence(row) ? (
              <MatchEvidenceSection
                evidence={row.matchEvidence as MatchEvidence}
              />
            ) : null}
          </>
        )}
      </div>

      <ActionBar
        row={row}
        dealbreaker={dealbreaker}
        onAction={onAction}
        onApplyOnSite={onApplyOnSite}
      />
    </>
  );
}

/** TierRing + tagline + (Nerd Pack: 5-axis grid). The number lives
 *  inside the ring disc only — never as a standalone "Fit N/100" line
 *  (MT-313). */
function RingRow({
  row,
  tier,
  showAxes,
}: {
  row: ScoreDrawerRow;
  tier: TierKey;
  showAxes: boolean;
}): React.ReactElement {
  void tier; // tier is rendered indirectly via the ring colours
  return (
    <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:gap-6">
      <TierRing score={row.score} size={104} stroke={4} />
      {showAxes ? (
        <div className="grid flex-1 grid-cols-1 gap-x-4 gap-y-2 text-sm sm:grid-cols-2">
          {(Object.keys(AXIS_LABELS) as (keyof typeof AXIS_LABELS)[]).map(
            (k) => (
              <AxisBar key={k} label={AXIS_LABELS[k]} value={row.axes[k]} />
            ),
          )}
        </div>
      ) : (
        <div className="flex-1">
          <div className="flex items-center gap-2">
            <div className="font-display text-2xl leading-tight text-foreground">
              {fitTagline(row.score)}
            </div>
            <NerdPackChip source="drawer" />
          </div>
          <p className="mt-1 text-sm leading-relaxed text-muted-foreground">
            {fitSubline(row.score)}
          </p>
        </div>
      )}
    </div>
  );
}

/** MT-312 — "How to pitch yourself" promoted above reasoning. No
 *  bordered card chrome; eyebrow + paragraph carry the separation. */
function PitchSection({
  hint,
  onCopy,
}: {
  hint: string;
  onCopy: () => void;
}): React.ReactElement {
  return (
    <section>
      <div className="flex items-center justify-between gap-2">
        <Eyebrow>How to pitch yourself</Eyebrow>
        <span className="text-[10px] uppercase tracking-[0.1em] text-muted-foreground">
          based on your résumé
        </span>
      </div>
      <div className="mt-1.5 flex items-start gap-3">
        <p className="flex-1 text-sm leading-relaxed text-foreground">
          {hint?.trim() || "No tailoring hint yet."}
        </p>
        <Button
          variant="ghost"
          size="icon"
          onClick={onCopy}
          aria-label="Copy tailoring hint to clipboard"
        >
          <Clipboard className="size-4" />
        </Button>
      </div>
    </section>
  );
}

/** Visual char cap for the rendered summary. MT-558: kept under the
 *  server-side 240-char cap so the trailing " …" marker never doubles
 *  up. The CSS line-clamp below is the secondary guard against prose
 *  that exceeds the char count due to wide glyphs / long words. */
const REASONING_SUMMARY_VISUAL_CHARS = 200;

function clampSummary(text: string): string {
  const trimmed = text.trim();
  if (trimmed.length <= REASONING_SUMMARY_VISUAL_CHARS) return trimmed;
  return trimmed.slice(0, REASONING_SUMMARY_VISUAL_CHARS - 1).trimEnd() + "…";
}

/** MT-311 / MT-316 — One-sentence summary in attributed voice. Falls
 *  back to ``firstSentence(reasoning)`` for legacy rows. Always plain
 *  text, never ``dangerouslySetInnerHTML`` (MT-104).
 *
 *  MT-558: char-clamped to ``REASONING_SUMMARY_VISUAL_CHARS`` and
 *  ``line-clamp-3`` so the sticky CTA on the mobile bottom-sheet stays
 *  above the fold. */
function ReasoningSection({
  row,
}: {
  row: ScoreDrawerRow;
}): React.ReactElement {
  const rawSummary =
    (row.reasoningSummary && row.reasoningSummary.trim()) ||
    firstSentence(row.reasoning ?? "") ||
    "We saw a signal we couldn't summarise — open the JD for the full picture.";
  const summary = clampSummary(rawSummary);
  return (
    <section>
      <Eyebrow>Why we surfaced this</Eyebrow>
      <p className="mt-1.5 line-clamp-3 text-sm leading-relaxed text-foreground">
        <span className="text-muted-foreground">Our agent thinks: </span>
        {summary}
      </p>
    </section>
  );
}

/** MT-318 — Concrete CV ↔ JD pairs. Caps each list at three items so
 *  the block stays scannable; the rest collapse into a "+N more"
 *  affordance. */
function MatchEvidenceSection({
  evidence,
}: {
  evidence: MatchEvidence;
}): React.ReactElement {
  const matched = evidence.matched.slice(0, 3);
  const missing = evidence.missing.slice(0, 3);
  const matchedExtra = Math.max(0, evidence.matched.length - matched.length);
  const missingExtra = Math.max(0, evidence.missing.length - missing.length);
  return (
    <section>
      <Eyebrow>What we matched</Eyebrow>
      <ul className="mt-1.5 space-y-1 text-sm leading-relaxed">
        {matched.length > 0 ? (
          <li>
            <span className="text-muted-foreground">Your CV → JD: </span>
            <span className="text-foreground">{matched.join(", ")}</span>
            {matchedExtra > 0 ? (
              <span className="text-muted-foreground"> +{matchedExtra} more</span>
            ) : null}
          </li>
        ) : null}
        {missing.length > 0 ? (
          <li>
            <span className="text-muted-foreground">
              JD asks, you don&apos;t list:{" "}
            </span>
            <span className="text-foreground">{missing.join(", ")}</span>
            {missingExtra > 0 ? (
              <span className="text-muted-foreground"> +{missingExtra} more</span>
            ) : null}
          </li>
        ) : null}
      </ul>
    </section>
  );
}

/** MT-317 — Polite empty state for dealbreaker rows. Replaces the
 *  insulting "Stretch role · 0/100" body with a single sentence that
 *  explains the platform-side filter. */
function DealbreakerEmpty({
  row,
}: {
  row: ScoreDrawerRow;
}): React.ReactElement {
  const copy =
    (row.dealbreakerReason && DEALBREAKER_COPY[row.dealbreakerReason]) ||
    DEALBREAKER_FALLBACK;
  return (
    <div
      role="status"
      aria-live="polite"
      data-testid="dealbreaker-empty"
      className="flex flex-col items-center gap-4 px-4 py-10 text-center sm:py-14"
    >
      <div className="grid size-16 place-items-center rounded-full border border-border bg-muted">
        <Lock className="size-6 text-muted-foreground" aria-hidden />
      </div>
      <div>
        <div className="font-display text-2xl leading-tight">
          Filtered for you, not by you.
        </div>
        <p className="mx-auto mt-2 max-w-sm text-sm leading-relaxed text-muted-foreground">
          {copy}
        </p>
        <p className="mt-2 text-xs text-muted-foreground">
          Nothing about your résumé. Nothing to fix on your side.
        </p>
        {row.url ? (
          <a
            href={row.url}
            target="_blank"
            rel="noopener noreferrer"
            className="mt-4 inline-flex items-center gap-1 text-xs text-muted-foreground underline-offset-4 hover:underline"
          >
            View the JD <ExternalLink className="size-3" />
          </a>
        ) : null}
      </div>
    </div>
  );
}

/** Sticky CTA + action bar. The primary CTA is the JD link itself
 *  (MT-314); the action bar is collapsed to Skip + ⋯ overflow
 *  (MT-304). Rejected rows lose the CTA and only render the reduced
 *  overflow. */
function ActionBar({
  row,
  dealbreaker,
  onAction,
  onApplyOnSite,
}: {
  row: ScoreDrawerRow;
  dealbreaker: boolean;
  onAction: (action: DrawerAction, rowId: string) => void;
  onApplyOnSite?: (rowId: string) => void;
}): React.ReactElement {
  const overflow = dealbreaker ? REJECTED_OVERFLOW : OVERFLOW_ACTIONS;
  const score = Math.round(row.score);
  const tier = tierForScore(score);

  const handleApplyOnSite = () => {
    track({
      name: "apply_click",
      props: { source: "drawer", jobId: Number(row.id), score, tier },
    });
    onApplyOnSite?.(row.id);
  };

  const handleMarkApplied = () => {
    track({
      name: "apply_click",
      props: { source: "drawer", jobId: Number(row.id), score, tier },
    });
    onAction("applied", row.id);
  };

  return (
    <div className="border-t border-border bg-background px-3 py-3 sm:px-4">
      {!dealbreaker ? (
        <div className="mb-2 flex items-stretch gap-2">
          {row.url ? (
            // We render a styled <a> directly so the button visual
            // matches the rest of the bar without depending on Radix's
            // asChild plumbing. The button.tsx primitive intentionally
            // ships without asChild (see its docstring); replicate the
            // primary-variant classes inline.
            <a
              href={row.url}
              target="_blank"
              rel="noopener noreferrer"
              onClick={handleApplyOnSite}
              data-testid="drawer-apply-cta"
              className={cn(
                "inline-flex flex-1 items-center justify-center gap-2 rounded-md border border-transparent",
                "bg-primary px-5 py-3 text-sm font-medium text-primary-foreground",
                "transition hover:opacity-90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
              )}
            >
              Apply on company site
              <ExternalLink className="size-4" />
            </a>
          ) : null}
          <Button
            size="lg"
            variant={row.url ? "ghost" : "default"}
            onClick={handleMarkApplied}
            className={row.url ? "" : "flex-1"}
            data-testid="drawer-mark-applied"
          >
            Mark applied
          </Button>
        </div>
      ) : null}
      <div className="flex items-center gap-2">
        <Button
          variant="ghost"
          size="lg"
          onClick={() => onAction("skip", row.id)}
          className="flex-1 justify-center gap-2"
          data-testid="drawer-skip"
        >
          <span>Skip</span>
          <kbd className="hidden rounded border border-border bg-muted px-1 font-mono text-[10px] text-muted-foreground sm:inline">
            s
          </kbd>
        </Button>
        <Popover>
          <PopoverTrigger asChild>
            <Button
              size="icon"
              variant="ghost"
              aria-label="More actions"
              className="size-11"
              data-testid="drawer-overflow"
            >
              <MoreHorizontal className="size-4" />
            </Button>
          </PopoverTrigger>
          <PopoverContent side="top" align="end" className="w-60 p-1">
            <ul role="menu" className="flex flex-col">
              {overflow.map((a) => (
                <li key={a.action} role="none">
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => onAction(a.action, row.id)}
                    className={cn(
                      "flex w-full items-center justify-between gap-2 rounded-md px-2 py-2 text-sm",
                      "text-foreground hover:bg-muted",
                      a.destructive &&
                        "text-destructive hover:bg-destructive/10",
                    )}
                  >
                    <span>{a.label}</span>
                    <kbd className="rounded border border-border bg-muted px-1 font-mono text-[10px] text-muted-foreground">
                      {a.key}
                    </kbd>
                  </button>
                </li>
              ))}
              {!dealbreaker
                ? PRIMARY_ACTIONS.filter((p) => p.action !== "skip").map((a) => (
                    <li key={a.action} role="none">
                      <button
                        type="button"
                        role="menuitem"
                        onClick={() => onAction(a.action, row.id)}
                        className="flex w-full items-center justify-between gap-2 rounded-md px-2 py-2 text-sm text-foreground hover:bg-muted"
                      >
                        <span>{a.label}</span>
                        <kbd className="rounded border border-border bg-muted px-1 font-mono text-[10px] text-muted-foreground">
                          {a.key}
                        </kbd>
                      </button>
                    </li>
                  ))
                : null}
            </ul>
          </PopoverContent>
        </Popover>
      </div>
    </div>
  );
}

function Eyebrow({
  children,
}: {
  children: React.ReactNode;
}): React.ReactElement {
  return (
    <div className="font-mono text-[10px] uppercase tracking-[0.14em] text-muted-foreground">
      {children}
    </div>
  );
}

function AxisBar({
  label,
  value,
}: {
  label: string;
  value: number;
}): React.ReactElement {
  const pct = Math.round((value / 10) * 100);
  return (
    <div className="flex items-center gap-3">
      <span className="w-20 font-mono text-[10px] uppercase tracking-[0.12em] text-muted-foreground">
        {label}
      </span>
      <div className="relative h-1.5 flex-1 overflow-hidden rounded-full bg-muted">
        <div
          className={cn(
            "absolute inset-y-0 left-0 rounded-full",
            value >= 8.5
              ? "bg-[color:var(--tier-applied)]"
              : value >= 7
                ? "bg-[color:var(--tier-next)]"
                : value >= 5
                  ? "bg-[color:var(--tier-maybe)]"
                  : "bg-[color:var(--tier-skip)]",
          )}
          style={{ width: `${pct}%` }}
        />
      </div>
      <span className="w-10 text-right font-mono text-xs tabular-nums text-foreground">
        {value.toFixed(1)}
      </span>
    </div>
  );
}
