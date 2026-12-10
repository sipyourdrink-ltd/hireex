import type { Locale } from "@/i18n";
import demoCopy from "@/messages/lanes/demo.json";

export type DemoCopyKey = keyof (typeof demoCopy)["en"];

function tc(locale: Locale, key: DemoCopyKey): string {
  const catalog = demoCopy[locale] as Partial<Record<DemoCopyKey, string>>;
  const template = catalog[key];
  if (template === undefined) {
    throw new Error(`Missing translation "${key}" for locale "${locale}"`);
  }
  return template;
}

export function demoCopyFor(locale: Locale, key: DemoCopyKey): string {
  return tc(locale, key);
}
