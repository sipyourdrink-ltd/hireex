/* InfoChip — keyed (i) glyph for admin surfaces.
 *
 * The repo already ships an `<InfoTip>` primitive (built on
 * FastTooltip). Operators don't want to wire a copy string at every
 * call site, so this component is a thin wrapper that:
 *
 *   1. Looks the explainer copy up by ``id`` from the bundled JSON map
 *      (web/src/data/admin-info-chips.json) — same key in EN + RU.
 *   2. Picks the locale automatically off ``next-intl::useLocale`` (with
 *      a fallback to EN), so the operator never has to thread a
 *      ``lang`` prop into every header cell.
 *   3. Renders nothing silently when the id is unknown — that way an
 *      unfinished migration leaves the surface usable instead of
 *      crashing the page on a missing key.
 *
 * Usage:
 *   <th>Runs/day <InfoChip id="plans.runs_per_day" /></th>
 *   <InfoChip id="users.impersonate" lang="ru" side="bottom" />
 *
 * Pure data + the locale resolver live in ``info-chip-data.ts`` so
 * the unit tests can exercise them without dragging React /
 * next-intl into the bare-node Vitest harness.
 */
"use client";

import { useLocale } from "next-intl";

import { InfoTip } from "@/components/ui/info-tip";

import {
  INFO_CHIP_COPY,
  type InfoChipLang,
  resolveLang,
} from "./info-chip-data";

export {
  INFO_CHIP_COPY,
  type InfoChipLang,
  type InfoChipMap,
  resolveLang,
} from "./info-chip-data";

interface InfoChipProps {
  /** Stable id keyed in admin-info-chips.json (e.g. ``plans.runs_per_day``). */
  id: string;
  /** Override the auto-detected locale; defaults to ``next-intl::useLocale``. */
  lang?: InfoChipLang;
  /** Forwarded to ``InfoTip`` so callers can flip the bubble below. */
  side?: "top" | "bottom" | "left" | "right";
  /** Optional className appended to the icon wrapper. */
  className?: string;
}

export function InfoChip({
  id,
  lang,
  side = "top",
  className,
}: InfoChipProps): React.ReactElement | null {
  const locale = useLocale();
  const resolved = resolveLang(locale, lang);
  const entry = INFO_CHIP_COPY[id];

  // Unknown id: render nothing rather than a broken glyph. The page
  // stays usable; a missing key shows up in dev via ``console.warn``
  // so the operator-facing build catches it without crashing on
  // production where dev tools may be closed.
  if (!entry) {
    if (
      typeof console !== "undefined" &&
      process.env.NODE_ENV !== "production"
    ) {
      console.warn(`[InfoChip] unknown id: ${id}`);
    }
    return null;
  }

  const text = entry[resolved] ?? entry.en;
  return (
    <InfoTip
      content={<span data-info-chip-id={id}>{text}</span>}
      side={side}
      className={className}
      aria-label={text}
    />
  );
}
