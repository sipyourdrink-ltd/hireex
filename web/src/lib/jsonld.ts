/**
 * JSON-LD schema builder library.
 *
 * Neutral structured-data helpers. No person or organisation identity
 * is attached to any node: there are no author, publisher, creator,
 * founder or ``sameAs`` fields. URLs come from the caller or from the
 * operator's ``NEXT_PUBLIC_SITE_URL`` (no default; unset → relative
 * URLs).
 *
 * Public surface
 * --------------
 * - ``websiteLD`` — WebSite node for the operator's deployment
 * - ``softwareApplicationLD`` — adapter / tool pages
 * - ``comparisonLD`` — vs-pages
 * - ``techArticleLD`` — CLI command reference
 * - ``datasetLD`` — public-domain salary / benchmark data pages
 * - ``howToLD`` — resume templates, JD decoder walkthroughs
 * - ``faqPageLD`` — universal for any page with FAQs
 * - ``articleLD`` — feature deep-dives, prose pages
 * - ``breadcrumbLD`` — universal nav helper
 */

/** Operator-configured public origin, without a trailing slash. Empty
 *  string when ``NEXT_PUBLIC_SITE_URL`` is unset. */
export const SITE_URL = (process.env.NEXT_PUBLIC_SITE_URL ?? "").trim().replace(/\/+$/, "");
export const SITE_NAME = "HireEx";

/** Plain JSON-LD object — what we render inside <script type="application/ld+json">. */
export type JsonLdNode = Record<string, unknown>;

// ---------------------------------------------------------------------------
// WebSite
// ---------------------------------------------------------------------------

export function websiteLD(): JsonLdNode {
  return {
    "@context": "https://schema.org",
    "@type": "WebSite",
    name: SITE_NAME,
    ...(SITE_URL ? { "@id": `${SITE_URL}/#website`, url: SITE_URL } : {}),
  };
}

// ---------------------------------------------------------------------------
// SoftwareApplication
// ---------------------------------------------------------------------------

export interface SoftwareApplicationMeta {
  name: string;
  url: string;
  description: string;
  applicationCategory?: string;
  operatingSystem?: string;
  codeRepository?: string;
  license?: string;
  pricePerUnit?: string;
  rating?: { value: string; count: string };
  programmingLanguage?: string;
  softwareRequirements?: string;
}

export function softwareApplicationLD(meta: SoftwareApplicationMeta): JsonLdNode {
  const node: JsonLdNode = {
    "@context": "https://schema.org",
    "@type": "SoftwareApplication",
    "@id": `${meta.url}#software`,
    name: meta.name,
    description: meta.description,
    url: meta.url,
    applicationCategory: meta.applicationCategory ?? "DeveloperApplication",
    operatingSystem: meta.operatingSystem ?? "Cross-platform",
    isAccessibleForFree: meta.pricePerUnit ? meta.pricePerUnit === "0" : true,
    offers: {
      "@type": "Offer",
      price: meta.pricePerUnit ?? "0",
      priceCurrency: "USD",
      availability: "https://schema.org/InStock",
    },
  };
  if (meta.codeRepository) node.codeRepository = meta.codeRepository;
  if (meta.license) node.license = meta.license;
  if (meta.programmingLanguage) node.programmingLanguage = meta.programmingLanguage;
  if (meta.softwareRequirements) node.softwareRequirements = meta.softwareRequirements;
  if (meta.rating) {
    node.aggregateRating = {
      "@type": "AggregateRating",
      ratingValue: meta.rating.value,
      ratingCount: meta.rating.count,
      bestRating: "5",
      worstRating: "1",
    };
  }
  return node;
}

// ---------------------------------------------------------------------------
// Comparison
// ---------------------------------------------------------------------------

export interface ComparisonProduct {
  name: string;
  url: string;
  description?: string;
}

export interface ComparisonMatrixRow {
  feature: string;
  productAValue: string;
  productBValue: string;
}

export interface ComparisonMeta {
  url: string;
  title: string;
  description: string;
  datePublished: string;
  dateModified?: string;
}

export function comparisonLD(
  productA: ComparisonProduct,
  productB: ComparisonProduct,
  matrix: ComparisonMatrixRow[],
  meta: ComparisonMeta,
): JsonLdNode {
  return {
    "@context": "https://schema.org",
    "@type": "TechArticle",
    "@id": meta.url,
    headline: meta.title,
    description: meta.description,
    datePublished: meta.datePublished,
    dateModified: meta.dateModified ?? meta.datePublished,
    mainEntityOfPage: { "@type": "WebPage", "@id": meta.url },
    about: [
      {
        "@type": "SoftwareApplication",
        name: productA.name,
        url: productA.url,
        ...(productA.description ? { description: productA.description } : {}),
      },
      {
        "@type": "SoftwareApplication",
        name: productB.name,
        url: productB.url,
        ...(productB.description ? { description: productB.description } : {}),
      },
    ],
    mentions: matrix.map((row) => ({
      "@type": "PropertyValue",
      name: row.feature,
      value: `${productA.name}: ${row.productAValue}; ${productB.name}: ${row.productBValue}`,
    })),
    inLanguage: "en",
  };
}

// ---------------------------------------------------------------------------
// TechArticle — CLI command reference
// ---------------------------------------------------------------------------

export interface TechArticleCommandFlag {
  flag: string;
  description: string;
  default?: string;
}

export interface TechArticleMeta {
  command: string;
  description: string;
  flags: TechArticleCommandFlag[];
  url: string;
  datePublished: string;
  dateModified?: string;
}

export function techArticleLD(meta: TechArticleMeta): JsonLdNode {
  return {
    "@context": "https://schema.org",
    "@type": "TechArticle",
    "@id": meta.url,
    headline: `${meta.command} — HireEx CLI reference`,
    description: meta.description,
    datePublished: meta.datePublished,
    dateModified: meta.dateModified ?? meta.datePublished,
    mainEntityOfPage: { "@type": "WebPage", "@id": meta.url },
    proficiencyLevel: "Beginner",
    mentions: meta.flags.map((f) => ({
      "@type": "PropertyValue",
      name: f.flag,
      description: f.description,
      ...(f.default !== undefined ? { defaultValue: f.default } : {}),
    })),
    inLanguage: "en",
  };
}

// ---------------------------------------------------------------------------
// Dataset — BLS salary pages
// ---------------------------------------------------------------------------

export interface DatasetPercentile {
  name: string;
  value: number;
  unit?: string;
}

export interface DatasetMeta {
  url: string;
  name: string;
  description: string;
  datePublished: string;
  sourceUrl: string;
  sourceName: string;
  license?: string;
  percentiles: DatasetPercentile[];
}

export function datasetLD(
  role: string,
  region: string,
  percentiles: DatasetPercentile[],
  source: { name: string; url: string },
  extra?: Partial<DatasetMeta>,
): JsonLdNode {
  const url = extra?.url ?? `${SITE_URL}/data/salary/${region}/${role}`;
  return {
    "@context": "https://schema.org",
    "@type": "Dataset",
    "@id": url,
    name: extra?.name ?? `${role} salaries — ${region}`,
    description:
      extra?.description ??
      `Public-domain salary distribution for ${role} in ${region}, sourced from ${source.name}.`,
    url,
    datePublished: extra?.datePublished ?? new Date().toISOString().slice(0, 10),
    isBasedOn: source.url,
    citation: `${source.name} — ${source.url}`,
    license: extra?.license ?? "https://www.usa.gov/government-works",
    distribution: percentiles.map((p) => ({
      "@type": "DataDownload",
      name: p.name,
      contentUrl: url,
      encodingFormat: "application/ld+json",
      ...(p.unit ? { unitText: p.unit } : {}),
      ...(typeof p.value === "number" ? { value: p.value } : {}),
    })),
  };
}

// ---------------------------------------------------------------------------
// HowTo — resume templates, walkthroughs
// ---------------------------------------------------------------------------

export interface HowToStep {
  name: string;
  text: string;
  image?: string;
  url?: string;
}

export interface HowToMeta {
  url: string;
  name: string;
  description: string;
  datePublished?: string;
  totalTimeISO?: string;
}

export function howToLD(steps: HowToStep[], meta: HowToMeta): JsonLdNode {
  return {
    "@context": "https://schema.org",
    "@type": "HowTo",
    "@id": meta.url,
    name: meta.name,
    description: meta.description,
    ...(meta.totalTimeISO ? { totalTime: meta.totalTimeISO } : {}),
    ...(meta.datePublished ? { datePublished: meta.datePublished } : {}),
    step: steps.map((s, idx) => ({
      "@type": "HowToStep",
      position: idx + 1,
      name: s.name,
      text: s.text,
      ...(s.url ? { url: s.url } : {}),
      ...(s.image ? { image: s.image } : {}),
    })),
  };
}

// ---------------------------------------------------------------------------
// FAQPage
// ---------------------------------------------------------------------------

export interface FaqEntry {
  question: string;
  answer: string;
}

export function faqPageLD(qaList: FaqEntry[]): JsonLdNode {
  if (!qaList || qaList.length === 0) {
    throw new Error("faqPageLD: qaList must contain at least one entry");
  }
  return {
    "@context": "https://schema.org",
    "@type": "FAQPage",
    mainEntity: qaList.map((q) => ({
      "@type": "Question",
      name: q.question,
      acceptedAnswer: {
        "@type": "Answer",
        text: q.answer,
      },
    })),
  };
}

// ---------------------------------------------------------------------------
// Article
// ---------------------------------------------------------------------------

export interface ArticleMeta {
  url: string;
  headline: string;
  description: string;
  datePublished: string;
  dateModified?: string;
  image?: string;
  keywords?: string[];
  readingMinutes?: number;
}

export function articleLD(meta: ArticleMeta): JsonLdNode {
  return {
    "@context": "https://schema.org",
    "@type": "Article",
    "@id": meta.url,
    headline: meta.headline,
    description: meta.description,
    datePublished: meta.datePublished,
    dateModified: meta.dateModified ?? meta.datePublished,
    mainEntityOfPage: { "@type": "WebPage", "@id": meta.url },
    inLanguage: "en",
    ...(meta.image ? { image: meta.image } : {}),
    ...(meta.keywords ? { keywords: meta.keywords.join(", ") } : {}),
    ...(meta.readingMinutes ? { timeRequired: `PT${meta.readingMinutes}M` } : {}),
  };
}

// ---------------------------------------------------------------------------
// BreadcrumbList
// ---------------------------------------------------------------------------

export interface Breadcrumb {
  name: string;
  url: string;
}

export function breadcrumbLD(crumbs: Breadcrumb[]): JsonLdNode {
  if (!crumbs || crumbs.length === 0) {
    throw new Error("breadcrumbLD: at least one crumb required");
  }
  return {
    "@context": "https://schema.org",
    "@type": "BreadcrumbList",
    itemListElement: crumbs.map((c, idx) => ({
      "@type": "ListItem",
      position: idx + 1,
      name: c.name,
      item: c.url,
    })),
  };
}
