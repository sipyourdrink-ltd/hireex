import type { Locale } from "@/i18n";
import copy from "@/messages/lanes/ai-label.json";

/** Marks text a model wrote, so nobody reads it as a checked fact. */
export function AiLabel({ locale }: { locale: Locale }) {
  return (
    <span className="inline-block w-fit rounded border border-border px-1 text-xs text-muted-foreground">
      {copy[locale].label}
    </span>
  );
}
