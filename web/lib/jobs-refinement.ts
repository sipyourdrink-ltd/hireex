import type { Locale } from "@/i18n";

/** Compact labels for the workbench and its portalled controls. */
const labels = {
  en: {
    filters: "Filters", view: "View", reasons: "Reasons", showReasons: "Show score explanations in the list",
    why: "Why {score}%?", unscored: "Not scored", noReason: "No explanation was saved for this score.",
    clarify: "What to clarify", explanation: "Match explanation", saved: "Saved", skills: "Skills match",
    noteSaved: "Note saved", dismiss: "Dismiss", until: "through", apply: "Apply filters",
    sort: "Sort by", newest: "Recently collected", ascending: "Ascending", descending: "Descending",
    invalid: "Minimum score must not exceed maximum score.", placeholder: "Job title, company or keyword",
    close: "Done", original: "Open original", backToOpen: "Mark as open", loadReason: "Show reason",
    hideReason: "Hide reason", failed: "Could not load this explanation.", details: "View match",
    posting: "From the job posting", profile: "From your profile", clear: "Clear all",
  },
  ru: {
    filters: "Фильтры", view: "Вид", reasons: "Причины", showReasons: "Показать причины оценок в списке",
    why: "Почему {score}%?", unscored: "Без оценки", noReason: "Для этой оценки нет сохранённого объяснения.",
    clarify: "Что уточнить", explanation: "Почему такая оценка", saved: "Сохранена", skills: "Совпадение навыков",
    noteSaved: "Заметка сохранена", dismiss: "Скрыть", until: "по", apply: "Применить фильтры",
    sort: "Сортировка", newest: "Недавно собранные", ascending: "По возрастанию", descending: "По убыванию",
    invalid: "Минимальная оценка должна быть не выше максимальной.", placeholder: "Должность, компания или ключевое слово",
    close: "Готово", original: "Открыть оригинал", backToOpen: "Вернуть в открытые", loadReason: "Показать причину",
    hideReason: "Скрыть причину", failed: "Не удалось загрузить объяснение.", details: "Разобрать оценку",
    posting: "Из вакансии", profile: "Из вашего профиля", clear: "Сбросить всё",
  },
  he: {
    filters: "מסננים", view: "תצוגה", reasons: "נימוקים", showReasons: "הצגת הסברים לציונים ברשימה",
    why: "למה {score}%?", unscored: "ללא ציון", noReason: "לא נשמר הסבר לציון הזה.",
    clarify: "מה כדאי לברר", explanation: "הסבר לציון", saved: "נשמרה", skills: "התאמת כישורים",
    noteSaved: "ההערה נשמרה", dismiss: "הסתרה", until: "עד", apply: "החלת מסננים",
    sort: "מיון לפי", newest: "נאספו לאחרונה", ascending: "סדר עולה", descending: "סדר יורד",
    invalid: "ציון המינימום לא יכול להיות גבוה מציון המקסימום.", placeholder: "תפקיד, חברה או מילת מפתח",
    close: "סיום", original: "פתיחת המודעה המקורית", backToOpen: "סימון כפתוחה", loadReason: "הצגת הנימוק",
    hideReason: "הסתרת הנימוק", failed: "טעינת ההסבר נכשלה.", details: "פרטי ההתאמה",
    posting: "ממודעת המשרה", profile: "מהפרופיל שלך", clear: "ניקוי הכול",
  },
} satisfies Record<Locale, Record<string, string>>;

export function jobsLabels(locale: Locale) {
  return labels[locale];
}

/** Render scores with the same rounding and bounds as TierRing. */
export function displayJobScore(score: number | undefined | null): number | null {
  return score == null || !Number.isFinite(score) ? null : Math.max(0, Math.min(100, Math.round(score)));
}
