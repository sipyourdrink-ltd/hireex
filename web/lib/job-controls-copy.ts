import type { Locale } from "@/i18n";
import messages from "@/messages/lanes/jobs-controls.json";

export function jobsCopy(locale: Locale) {
  return messages[locale];
}
