/* Pure data + helpers for the admin InfoChip component.
 *
 * Kept separate from ``InfoChip.tsx`` so the unit tests can import
 * ``INFO_CHIP_COPY`` and ``resolveLang`` without dragging in JSX,
 * ``next-intl::useLocale`` or any other React-only module. The
 * component file re-exports both for callers that prefer a single
 * import surface.
 */
import infoChips from "../../data/admin-info-chips.json";

export type InfoChipLang = "en" | "ru";

export type InfoChipMap = Record<string, Record<InfoChipLang, string>>;

export const INFO_CHIP_COPY: InfoChipMap = infoChips as InfoChipMap;

/** Collapse a ``next-intl`` locale code into the EN / RU subset we
 *  ship copy for. Anything outside ``ru-*`` falls back to EN so an
 *  unsupported locale (he-IL, fr-FR, …) still renders a usable chip. */
export function resolveLang(
  raw: string,
  override?: InfoChipLang,
): InfoChipLang {
  if (override === "en" || override === "ru") return override;
  return raw.toLowerCase().startsWith("ru") ? "ru" : "en";
}
