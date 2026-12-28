"use client";

import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { useEffect, useState, type ReactNode } from "react";

import { localePath, type Locale } from "@/i18n";
import { API_BASE } from "@/lib/api-base";
import copy from "@/messages/lanes/about.json";

type Named = { id: string; label: string };

export type AboutInfo = {
  version: string;
  sha: string;
  multi_user: boolean;
  demo: boolean;
  operator: { name: string | null; contact: string | null } | null;
  operator_missing: boolean;
  source_url: string;
  source_url_configured: boolean;
  privacy_url: string | null;
  license_name: string;
  license_id: string;
  required_notices: string[];
  sources: Named[];
  providers: Named[];
  mail_enabled: boolean;
};

/** The signed-in person's own choices; unknown when signed out. */
type Yours = {
  model: { provider: string; model: string | null } | null;
  sources: string[] | null;
};

export type AboutKey = keyof typeof copy.en;

export function aboutCopy(locale: Locale, key: AboutKey): string {
  return copy[locale]?.[key] ?? copy.en[key];
}

async function read<T>(path: string): Promise<T | null> {
  try {
    const response = await fetch(`${API_BASE}${path}`, { cache: "no-store", credentials: "same-origin" });
    return response.ok ? ((await response.json()) as T) : null;
  } catch {
    return null;
  }
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="grid gap-2">
      <h2 className="mt-6 text-xl font-semibold">{title}</h2>
      {children}
    </section>
  );
}

export default function About({ locale }: { locale: Locale }) {
  const [info, setInfo] = useState<AboutInfo | null>(null);
  const [failed, setFailed] = useState(false);
  const [yours, setYours] = useState<Yours>({ model: null, sources: null });
  const t = (key: AboutKey) => aboutCopy(locale, key);

  useEffect(() => {
    let live = true;
    void (async () => {
      const about = await read<AboutInfo>("/about");
      if (!live) return;
      if (!about) {
        setFailed(true);
        return;
      }
      setInfo(about);
      if (about.demo) return;
      const [model, settings] = await Promise.all([
        read<{ provider: string; model: string | null }>("/llm/settings"),
        read<{ sources: Record<string, boolean> }>("/settings"),
      ]);
      if (!live) return;
      setYours({
        model,
        sources: settings
          ? Object.entries(settings.sources).filter(([, on]) => on).map(([id]) => id)
          : null,
      });
    })();
    return () => {
      live = false;
    };
  }, []);

  const label = (list: Named[], id: string) => list.find((item) => item.id === id)?.label ?? id;

  return (
    <main className="shell-main">
      <article className="shell-page legal-page mx-auto w-full max-w-[72ch] leading-relaxed" aria-labelledby="about-heading">
        <header>
          <Link href={localePath(locale, "/")} className="legal-return">
            <ArrowLeft className="size-4" aria-hidden /> Hireex
          </Link>
          <h1 id="about-heading" className="text-balance">{t("title")}</h1>
          {info ? (
            <p className="shell-lede text-sm">
              {t("version")}: <bdi>{info.version} ({info.sha.slice(0, 7)})</bdi>
            </p>
          ) : null}
        </header>
        {failed ? <p role="alert">{t("error")}</p> : null}
        {!info && !failed ? <p role="status">{t("loading")}</p> : null}
        {info ? (
          <>
            {info.demo ? (
              <p>
                {t("demo")}{" "}
                <Link href={localePath(locale, "/legal/demo")} className="underline">{t("demo.notice")}</Link>
              </p>
            ) : null}
            <Section title={t("operator")}>
              {info.operator_missing ? (
                <p role="alert" className="text-destructive">{t("operator.missing")}</p>
              ) : null}
              {info.operator ? (
                <dl className="grid gap-1">
                  {info.operator.name ? (
                    <div><dt className="inline">{t("operator.name")}: </dt><dd className="inline"><bdi>{info.operator.name}</bdi></dd></div>
                  ) : null}
                  {info.operator.contact ? (
                    <div><dt className="inline">{t("operator.contact")}: </dt><dd className="inline"><bdi>{info.operator.contact}</bdi></dd></div>
                  ) : null}
                </dl>
              ) : info.multi_user ? null : (
                <p>{t("operator.local")}</p>
              )}
              <p>
                {info.privacy_url ? (
                  <>
                    <a href={info.privacy_url} className="underline" rel="noopener noreferrer">{t("privacy.operator")}</a>
                    {" · "}
                  </>
                ) : null}
                <Link href={localePath(locale, "/legal/privacy")} className="underline">{t("privacy.software")}</Link>
              </p>
            </Section>
            <Section title={t("license")}>
              <p>
                {t("license.lede")}{" "}
                <a href={`${API_BASE}/about/license`} className="underline">{info.license_name}</a>
              </p>
              {info.required_notices.map((notice) => (
                <p key={notice} lang="en" dir="ltr">{notice}</p>
              ))}
            </Section>
            <Section title={t("source")}>
              <p>{t("source.lede")}</p>
              <p dir="ltr">
                <a href={info.source_url} className="underline break-all" rel="noopener noreferrer">{info.source_url}</a>
              </p>
              {info.source_url_configured ? null : <p className="text-sm">{t("source.default")}</p>}
            </Section>
            {info.demo ? null : (
              <>
                <Section title={t("providers")}>
                  {yours.model ? (
                    <p>
                      {t("providers.yours")}{" "}
                      <bdi>
                        {yours.model.provider === "none"
                          ? t("providers.none")
                          : [label(info.providers, yours.model.provider), yours.model.model].filter(Boolean).join(", ")}
                      </bdi>
                    </p>
                  ) : null}
                  <p>{t("providers.each")} <bdi>{info.providers.map((item) => item.label).join(", ")}</bdi></p>
                  {info.mail_enabled ? <p>{t("mail")}</p> : null}
                </Section>
                <Section title={t("sources")}>
                  {yours.sources ? (
                    <p data-testid="about-sources">
                      {yours.sources.length > 0 ? (
                        <>{t("sources.yours")} <bdi>{yours.sources.map((id) => label(info.sources, id)).join(", ")}</bdi></>
                      ) : t("sources.none")}
                    </p>
                  ) : null}
                  <p>{t("sources.available")} <bdi>{info.sources.map((item) => item.label).join(", ")}</bdi></p>
                </Section>
              </>
            )}
            <Section title={t("notices")}>
              <p>
                <a href={`${API_BASE}/about/notices`} className="underline">{t("notices.link")}</a>
              </p>
            </Section>
          </>
        ) : null}
      </article>
    </main>
  );
}
