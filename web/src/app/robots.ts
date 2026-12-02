/* MT-613 — crawler directives.
 *
 * Indexing is opt-in. The site URL comes from ``NEXT_PUBLIC_SITE_URL``
 * (no default) and indexing is only allowed when the operator also sets
 * ``NEXT_PUBLIC_ALLOW_INDEXING=true``. When either is missing every
 * crawler is disallowed, which keeps self-hosted, preview and staging
 * deploys out of search indexes. Authenticated surfaces are always
 * disallowed so crawlers do not burn budget on 401 walls.
 *
 * Explicit allow-rules for AI crawlers and alternative search engines:
 * some bots' policy engines match the most-specific record and skip
 * the wildcard, so listing them by name is required for them to honour
 * the allow.
 */

import type { MetadataRoute } from "next";

function resolveSiteUrl(): string | null {
  const raw = process.env.NEXT_PUBLIC_SITE_URL?.trim();
  return raw ? raw.replace(/\/+$/, "") : null;
}

const COMMON_DISALLOW = [
  "/admin",
  "/account",
  "/onboarding",
  "/api",
  "/triage",
  "/agent",
  "/history",
];

/* AI / search / social-preview bots we explicitly allow. Sorted
   alphabetically inside each bucket for diff-readability. */
const ALLOWED_BOTS = [
  // OpenAI
  "GPTBot",
  "ChatGPT-User",
  "OAI-SearchBot",
  // Anthropic
  "ClaudeBot",
  "Claude-Web",
  "Claude-SearchBot",
  "Claude-User",
  "Anthropic-ai",
  // Google / Apple / Meta
  "Google-Extended",
  "Googlebot",
  "Applebot",
  "Applebot-Extended",
  "meta-externalagent",
  "FacebookBot",
  // Perplexity / Bing / others
  "PerplexityBot",
  "PerplexityBot-User",
  "Bingbot",
  "CCBot",
  "cohere-ai",
  "cohere-training-data-crawler",
  "Amazonbot",
  "DuckAssistBot",
  "YouBot",
  "Bytespider",
  "Diffbot",
  "Timpibot",
  "Mistral-AI-Bot",
  "Kagibot",
  // Tier-2 search engines: IndexNow protocol participants + free-tier
  // alternative search engines that need explicit allows.
  "YandexBot",
  "YandexImages",
  "MojeekBot",
  "YepBot",
  "SeznamBot",
  "Yeti",
  "MarginaliaBot",
  "DuckDuckBot",
  "BraveBot",
  "PetalBot",
  "Qwantify",
  // Social preview bots — not AI training, but the unfurl drives clicks
  "FacebookExternalHit",
  "LinkedInBot",
  "Twitterbot",
  "Slackbot",
  "Discordbot",
] as const;

export default function robots(): MetadataRoute.Robots {
  const siteUrl = resolveSiteUrl();
  const allowIndexing = process.env.NEXT_PUBLIC_ALLOW_INDEXING === "true";
  // No configured site URL, or indexing not explicitly enabled: refuse
  // to be indexed at all.
  if (!siteUrl || !allowIndexing) {
    return {
      rules: [{ userAgent: "*", disallow: "/" }],
    };
  }

  const aiBotRules = ALLOWED_BOTS.map((bot) => ({
    userAgent: bot,
    allow: "/",
    disallow: COMMON_DISALLOW,
  }));

  return {
    rules: [
      {
        userAgent: "*",
        allow: "/",
        disallow: COMMON_DISALLOW,
      },
      ...aiBotRules,
    ],
    sitemap: `${siteUrl}/sitemap.xml`,
    host: siteUrl,
  };
}
