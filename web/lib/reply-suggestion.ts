import type { JobAction } from "@/lib/jobs-api";

type Event = "applied" | "interview" | "offer" | "rejected";

const phrases: Record<Event, RegExp> = {
  applied: /(?:we(?:'ve| have)? received your application|thank you for applying|your application (?:has been|was) received|получили ваш отклик|ваш отклик (?:принят|получен)|заявка принята|קיבלנו את מועמדותך|מועמדותך התקבלה)/iu,
  interview: /(?:invite you (?:to|for) (?:an? |the )?interview|schedule (?:an? |your )?interview|приглашаем (?:вас )?на (?:интервью|собеседование)|созвонимся на интервью|להזמין אותך לראיון|נשמח לתאם ראיון)/iu,
  offer: /(?:pleased to offer you (?:the |a )?(?:role|position|job)|рады предложить вам (?:должность|работу)|שמחים להציע לך את המשרה)/iu,
  rejected: /(?:(?:decided|chosen) to (?:move forward|proceed) with (?:an)?other candidates?|(?:will not|won't|unable to|not able to) (?:be moving|move) forward with your (?:application|candidacy)|(?:will not|won't|cannot) proceed(?=\s*(?:[.!?]|$))|not been selected|решили (?:продолжить|двигаться дальше) с другими кандидатами|не готовы продолжить|на этот раз продолжить не сможем|החלטנו להתקדם עם מועמדים אחרים|לא נוכל להתקדם עם מועמדותך)/iu,
};

export type ReplyReview =
  | { kind: "unknown" | "mixed" | "reference" | "same" }
  | { kind: "suggest"; action: Event; evidence: string };

// A pasted thread can contain older decisions. Require a second header
// before treating an unquoted Outlook "From:" line as a thread boundary.
function latestReply(input: string): string {
  const lines = input.replace(/[’‘]/g, "'").split(/\r?\n/u);
  const end = lines.findIndex((line, index) => {
    if (/^\s*(?:>|-{2,}\s*(?:original message|forwarded message|исходное сообщение|пересылаемое сообщение)|on .{1,220} wrote:|.{1,160} (?:написал[аи]?|כתב[ה]?):)/iu.test(line)) return true;
    if (!/^\s*(?:from|от|מאת):\s*\S/iu.test(line)) return false;
    const next = lines[index + 1]?.trim() || lines[index + 2]?.trim() || "";
    return /^(?:sent|date|to|subject|отправлено|дата|кому|тема|נשלח|אל|נושא):\s*\S/iu.test(next);
  });
  return (end < 0 ? lines : lines.slice(0, end)).join(" ").replace(/\s+/gu, " ").trim();
}

// Only the user chooses the application. A posting ID is not an application ID.
export function reviewReply(input: string, current: JobAction): ReplyReview {
  const text = latestReply(input);
  if (/(?:application|requisition|заявк[аи]|отклик[ау]?|בקשה|מועמדות)\s*(?:id|number|no\.?)?\s*[:#№-]?\s*[a-zа-я]{0,8}-?\d+|(?:^|\s)[a-z]{1,6}-\d{2,}\b/iu.test(text)) {
    return { kind: "reference" };
  }
  if (/other (?:role|position|search)|one of the searches|другой вакансии|משרה אחרת/iu.test(text)) return { kind: "mixed" };
  // A decision alongside a still-open application cannot be assigned to a role.
  if (phrases.rejected.test(text) && /\b(?:application|role|position)\b[^.!?]{0,80}\bunder review\b/iu.test(text)) {
    return { kind: "mixed" };
  }
  // Examples, provisional outcomes and prerequisites are not decisions.
  if (
    /\b(?:template|sample|example)\b[^.!?]{0,80}[\s:]["'“«]/iu.test(text) ||
    /\bnot been selected\b[^.!?]{0,80}\b(?:yet|so far|as of now)\b/iu.test(text) ||
    /\bbefore (?:we |i |you |they )?(?:can |could )?(?:schedule|invite you)\b/iu.test(text)
  ) {
    return { kind: "unknown" };
  }
  if (/haven't decided|have not decided|no decision|not yet|please (?:send|submit|provide|upload)|\b(?:until|unless|without|pending)\b|до тех пор|пока не получим|עד שנקבל|not (?:going to |able to |ready to )?(?:invite you|schedule)|не приняли|не решили|пока не|не приглашаем|טרם החלטנו|עדיין לא|לא החלטנו/iu.test(text)) {
    return { kind: "unknown" };
  }
  const events = (Object.keys(phrases) as Event[]).filter((event) => phrases[event].test(text));
  if (events.length === 0) return { kind: "unknown" };
  if (events.length > 1) return { kind: "mixed" };
  // Recognised negative outcomes are complete phrases. Any other negative
  // or conditional wording makes a positive substring unsafe to suggest.
  const context = text.replace(phrases.rejected, " ");
  if (/(?:\b(?:no|not|never|cannot|unable|if|unless|might|may|won't)\b|n['’]t\b|(?:^|\s)(?:не|нет|если|никогда|пока|לא|טרם|אם|אין)(?:\s|$))/iu.test(context)) {
    return { kind: "unknown" };
  }
  const action = events[0];
  const allowed =
    ((current === "open" || current === "saved") && action === "applied") ||
    (current === "applied" && action !== "applied") ||
    (current === "interview" && (action === "offer" || action === "rejected"));
  if (!allowed) return { kind: "same" };
  return { kind: "suggest", action, evidence: text.match(phrases[action])![0] };
}
