import type { Locale } from "@/i18n";
import type { PublicJobCard } from "@/lib/jobs-api";
import copy from "@/messages/lanes/public-job-evidence.json";

const fields = ["hiring_region", "work_mode", "salary", "work_authorization", "status"] as const;

export function PublicJobEvidence({ card, locale }: { card: PublicJobCard; locale: Locale }) {
  const labels = copy[locale];
  return (
    <section className="min-w-0 space-y-2 text-sm [overflow-wrap:anywhere]">
      <h3 className="font-semibold">{labels.heading}</h3>
      <p>{labels.checked} · {card.last_checked
        ? <time dateTime={card.last_checked}>{new Date(card.last_checked).toLocaleString(locale)}</time>
        : labels.unknown}</p>
      {fields.map((field) => {
        const rows = card.sources.filter((row) => row.field === field);
        if (!rows.length) return null;
        const value = field === "status" ? labels[card.status] : card.fields[field];
        return <details key={field}>
          <summary className="cursor-pointer">
            {labels[field]} · <bdi>{value ?? labels.unknown}</bdi>
            {card.conflicts[field]?.length > 0 && <> · {labels.conflict}</>}
          </summary>
          <ul className="space-y-1 ps-4">{rows.map((row, index) => (
            <li key={index}><q dir="auto">{row.quote}</q>{" · "}
              <a className="underline" href={row.source} target="_blank" rel="noreferrer">{new URL(row.source).hostname}</a>
              {" · "}{labels[row.kind]}{" · "}
              <time dateTime={row.observed_at}>{new Date(row.observed_at).toLocaleDateString(locale)}</time>
              {!row.fresh && <> · {labels.expired}</>}
            </li>
          ))}</ul>
        </details>;
      })}
    </section>
  );
}
