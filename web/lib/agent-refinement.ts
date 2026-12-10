import type { Locale } from "@/i18n";
import discovery from "@/messages/lanes/discovery.json";

export function runLabel(locale: Locale, status: string) {
  const key = `discovery.status.${status}` as keyof typeof discovery.en;
  return discovery[locale][key] ?? status;
}

const cadenceKeys: Record<number, keyof typeof discovery.en> = {
  3600: "discovery.cadenceHourly",
  21600: "discovery.cadence6h",
  43200: "discovery.cadence12h",
  86400: "discovery.cadenceDaily",
  259200: "discovery.cadence3d",
  604800: "discovery.cadenceWeekly",
};

export function cadenceLabel(locale: Locale, seconds: number) {
  const key = cadenceKeys[seconds];
  return key ? discovery[locale][key] : null;
}

export const inboxCopy = {
  en: {
    unreadOnly: "Unread only",
    noUnreadLoaded: "No unread notifications in the loaded list.",
    delivery: "Delivery settings",
  },
  ru: {
    unreadOnly: "Только непрочитанные",
    noUnreadLoaded: "Среди загруженных уведомлений нет непрочитанных.",
    delivery: "Настройки доставки",
  },
  he: {
    unreadOnly: "רק הודעות שלא נקראו",
    noUnreadLoaded: "אין התראות שלא נקראו ברשימה שנטענה.",
    delivery: "הגדרות מסירה",
  },
} satisfies Record<Locale, Record<string, string>>;
