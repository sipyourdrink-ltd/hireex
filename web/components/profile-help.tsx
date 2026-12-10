import { ArrowUpRight } from "lucide-react";

import type { Locale } from "@/i18n";
import copy from "@/messages/lanes/profile-help.json";

const external = { target: "_blank", rel: "noopener noreferrer" } as const;

export function ProfileHelp({ locale }: { locale: Locale }) {
  const text = copy[locale];
  return (
    <details className="hx-disclosure text-sm">
      <summary className="min-h-11 cursor-pointer rounded-md py-3 font-medium focus-visible:ring-2 focus-visible:ring-ring">
        {text.title}
      </summary>
      <div className="space-y-3 rounded-lg border border-border p-4">
        <p>{text.start}</p>
        {[
          { url: "https://regularcv.com/", label: text.design, detail: text.email },
          { url: "https://getandantino.com/?lang=" + locale, label: text.notes, detail: text.mac },
        ].map(({ url, label, detail }) => (
          <div key={url}>
            <a href={url} {...external} className="inline-flex min-h-11 items-center gap-1 underline underline-offset-4">
              <span>{label}</span>
              <ArrowUpRight aria-hidden="true" className="size-4 shrink-0" />
              <span className="sr-only">{text.external}</span>
            </a>
            <p className="text-muted-foreground">{detail}</p>
          </div>
        ))}
        <p className="text-xs text-muted-foreground">{text.privacy}</p>
      </div>
    </details>
  );
}

export function ProjectCredit({ locale }: { locale: Locale }) {
  const text = copy[locale];
  return (
    <details className="hx-disclosure mt-6 border-t border-border pt-2 text-sm text-muted-foreground">
      <summary className="min-h-11 cursor-pointer rounded-md py-3 focus-visible:ring-2 focus-visible:ring-ring">
        {text.about}
      </summary>
      <p>{text.credit}</p>
      <a href="https://bernstein.run/" {...external}
        className="inline-flex min-h-11 items-center rounded-sm focus-visible:ring-2 focus-visible:ring-ring">
        <span dir="ltr" className="inline-flex h-5 w-[132px] overflow-hidden rounded-[3px] border border-[#30363d] text-[11px] leading-[18px]">
          <span className="w-16 bg-[#0d1117] text-center text-[#e6edf3]">built with</span>{" "}
          <span className="flex-1 bg-[#f5a524] text-center font-serif text-xs font-semibold italic leading-[18px] text-[#0d1117]">Bernstein</span>
        </span>
        <span className="sr-only">{text.external}</span>
      </a>
    </details>
  );
}
