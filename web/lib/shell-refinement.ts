import { formatNumber, type Locale } from "@/i18n";

const labels = {
  en: {
    apiReady: "API Ready",
    preferences: "Account and appearance",
    results: "Saved match results",
    review: "View scores",
    why: "See match details",
    weak: "No strong matches among the jobs shown.",
    criterion: "Criterion",
    nextRun: "Next search",
    unknownRun: "Check search status",
    noBatch: "No unscored jobs in this batch.",
    first: "Top saved match",
    commands: "Ctrl / ⌘ K",
    autoHelp: "How automatic search works",
  },
  ru: {
    apiReady: "API готов",
    preferences: "Аккаунт и оформление",
    results: "Сохранённые результаты оценки",
    review: "Посмотреть оценки",
    why: "Разобрать оценку",
    weak: "Среди показанных вакансий сильных совпадений нет.",
    criterion: "Критерий",
    nextRun: "Следующий поиск",
    unknownRun: "Проверить статус поиска",
    noBatch: "В этой выборке нет вакансий без оценки.",
    first: "Лучшая сохранённая вакансия",
    commands: "Ctrl / ⌘ K",
    autoHelp: "Как работает автопоиск",
  },
  he: {
    apiReady: "ה־API מוכן",
    preferences: "חשבון ותצוגה",
    results: "תוצאות התאמה שמורות",
    review: "הצגת ציונים",
    why: "פרטי ההתאמה",
    weak: "אין התאמות חזקות בין המשרות המוצגות.",
    criterion: "קריטריון",
    nextRun: "החיפוש הבא",
    unknownRun: "בדיקת מצב החיפוש",
    noBatch: "אין משרות ללא ציון בקבוצה הזו.",
    first: "ההתאמה השמורה המובילה",
    commands: "Ctrl / ⌘ K",
    autoHelp: "איך עובד החיפוש האוטומטי",
  },
} as const;

export function shellCopy(locale: Locale) {
  return labels[locale];
}

// The stats endpoint counts postings, not the size of the next eligible batch.
export function scoringSummary(locale: Locale, scored: number, total: number): string {
  const done = formatNumber(locale, scored);
  const all = formatNumber(locale, total);
  if (locale === "ru") {
    const noun = new Intl.PluralRules("ru").select(total) === "one" ? "вакансии" : "вакансий";
    return `Оценено ${done} из ${all} ${noun}`;
  }
  if (locale === "he") return `ניתן ציון ל־${done} מתוך ${all} משרות`;
  return `${done} of ${all} ${total === 1 ? "job" : "jobs"} scored`;
}

export function scoreBatchLabel(locale: Locale, limit: number, more: boolean): string {
  const count = formatNumber(locale, limit);
  if (locale === "ru") return `Оценить ${more ? "ещё " : ""}до ${count} вакансий`;
  if (locale === "he") return `דירוג של עד ${count} משרות${more ? " נוספות" : ""}`;
  return `Score up to ${count}${more ? " more" : ""} jobs`;
}
