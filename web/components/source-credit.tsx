/**
 * The one credit shown beside a posting: the source's name, linked to the
 * original posting with a followed link. Brand names are not translated.
 */

const SOURCE_NAMES: Record<string, string> = {
  airtable: "Airtable",
  ashby: "Ashby",
  greenhouse: "Greenhouse",
  jobicy: "Jobicy",
  lever: "Lever",
  remoteok: "Remote OK",
  rippling: "Rippling",
  smartrecruiters: "SmartRecruiters",
  workable: "Workable",
};

export function sourceName(source: string): string {
  return SOURCE_NAMES[source] ?? source;
}

function webAddress(url: string | null | undefined): URL | null {
  try {
    const parsed = new URL(url ?? "");
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed : null;
  } catch {
    return null;
  }
}

/** Remote OK asks to see the referral, so its links keep the referrer. */
export function linkRel(url: string | null | undefined): string {
  const host = webAddress(url)?.hostname.replace(/^www\./, "");
  return host === "remoteok.com" ? "noopener" : "noopener noreferrer";
}

export function SourceCredit({ source, url, className, touch = false }: {
  source: string;
  url?: string | null;
  className?: string;
  /** Give the link a 44 px hit area inside dense job rows. */
  touch?: boolean;
}) {
  if (!webAddress(url)) return <bdi className={className}>{sourceName(source)}</bdi>;
  return (
    <a
      className={["underline underline-offset-2",
        touch ? "inline-flex min-h-11 min-w-11 items-center" : "", className ?? ""].filter(Boolean).join(" ")}
      data-touch-target={touch ? "44" : undefined}
      href={url ?? undefined}
      target="_blank"
      rel={source === "remoteok" ? "noopener" : linkRel(url)}
      data-source-credit={source}
    >
      <bdi>{sourceName(source)}</bdi>
    </a>
  );
}
