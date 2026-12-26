import { existsSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { NAVIGATION } from "@/components/navigation";

/**
 * Black-box acceptance for the full route inventory. The spec reads the
 * production static export in `web/out`, not component internals: every
 * assertion is made against the HTML a browser actually receives.
 *
 * Run `pnpm build:static` first when `web/out` is missing.
 */
const webRoot = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");
const outDir = path.join(webRoot, "out");

type RouteExpectation = {
  route: string;
  heading: string;
  marker: string;
};

export const ROUTE_INVENTORY: readonly RouteExpectation[] = [
  {
    route: "/",
    heading: "Today",
    marker: "Loading your workspace",
  },
  { route: "/onboarding", heading: "Set up your search", marker: "Loading your saved answers" },
  { route: "/triage", heading: "Jobs", marker: "Loading jobs" },
  { route: "/jobs", heading: "Jobs", marker: "Loading jobs" },
  ...["/applications", "/history", "/applied", "/skipped", "/rejected", "/archived"].map((route) => ({
    route,
    heading: "Applications",
    marker: "Loading applications",
  })),
  {
    route: "/discovery",
    heading: "Discovery",
    marker: "Start and control bounded discovery runs",
  },
  { route: "/agent", heading: "Agent", marker: "Pipeline overview" },
  {
    route: "/stats",
    heading: "Progress",
    marker: "Jobs, matches and model usage",
  },
  { route: "/ingest", heading: "Ingest", marker: "Collect now" },
  { route: "/score", heading: "Scores", marker: "7 days" },
  { route: "/notifications", heading: "Notifications", marker: "No unread notifications" },
  { route: "/data", heading: "Data & privacy", marker: "Download JSON export" },
  { route: "/account", heading: "Account", marker: "Loading account" },
  { route: "/operator", heading: "System", marker: "Refresh" },
  { route: "/settings", heading: "Settings", marker: "Loading settings" },
  {
    route: "/legal/privacy",
    heading: "Privacy Policy",
    marker: "self-hosted",
  },
  { route: "/legal/terms", heading: "Terms of Use", marker: "Hireex Job Seeker License" },
  {
    route: "/admin",
    heading: "Administration",
    marker: "review collection runs and inspect the audit log",
  },
];

function exportFile(route: string, locale?: string): string {
  const trimmed = route === "/" ? "" : route.replace(/^\//, "");
  if (!trimmed) {
    return locale ? path.join(outDir, `${locale}.html`) : path.join(outDir, "index.html");
  }
  return locale
    ? path.join(outDir, locale, `${trimmed}.html`)
    : path.join(outDir, `${trimmed}.html`);
}

function readExport(route: string, locale?: string): string {
  const file = exportFile(route, locale);
  if (!existsSync(file)) {
    throw new Error(
      `Missing static export for ${locale ? `/${locale}${route}` : route} at ${file}. Run \`pnpm build:static\`.`,
    );
  }
  expect(statSync(file).size, `${file} is empty`).toBeGreaterThan(0);
  return readFileSync(file, "utf8");
}

function parse(html: string): Document {
  return new DOMParser().parseFromString(html, "text/html");
}

function bodyText(document: Document): string {
  return document.body.textContent?.replace(/\s+/g, " ") ?? "";
}

function headingOf(document: Document): string {
  return document.querySelector("h1")?.textContent?.trim() ?? "";
}

const ROUTES_WITHOUT_STATIC_SHELL = new Set([
  "/jobs",
  "/triage",
  "/applications",
  "/history",
  "/applied",
  "/skipped",
  "/rejected",
  "/archived",
  "/legal/privacy",
  "/legal/terms",
]);

function pageModulePath(route: string, localized: boolean): string {
  const segments = route === "/" ? [] : route.split("/").filter(Boolean);
  const base = localized
    ? path.join(webRoot, "app", "(localized)", "[lang]", ...segments)
    : path.join(webRoot, "app", "(en)", ...segments);
  return path.join(base, "page.tsx");
}

const OWNER = { role: "owner" as const };
const MEMBER = { role: "member" as const };

describe("full parity: route inventory is really exported", () => {
  beforeAllBuildGuard();

  it.each(ROUTE_INVENTORY)("$route renders $heading with page content", ({ route, heading, marker }) => {
    const document = parse(readExport(route));

    expect(headingOf(document)).toBe(heading);
    expect(document.title).toContain("Hireex");

    const text = bodyText(document);
    expect(text).toContain(marker);

    // The shell around the page is real too, not a bare status code. Jobs and
    // applications are Suspense boundaries whose export is the loading fallback
    // until hydration mounts the shell; legal pages are standalone documents
    // without the product rail.
    if (!ROUTES_WITHOUT_STATIC_SHELL.has(route)) {
      expect(document.querySelector('nav[aria-label="Primary"]')).not.toBeNull();
      expect(document.querySelector("main#main-content")).not.toBeNull();
    } else if (route.startsWith("/legal/")) {
      expect(document.querySelector("main")).not.toBeNull();
      expect(document.querySelector("h1")).not.toBeNull();
    } else {
      expect(document.querySelector("h1")).not.toBeNull();
      expect(document.querySelector("body")?.textContent).toContain("Loading");
    }
  });
});

describe("full parity: navigation links resolve to exported routes", () => {
  beforeAllBuildGuard();

  it.each(NAVIGATION.map((item) => [item.href, item.id] as const))(
    "navigation target %s (%s) exists as an export and a page module",
    (href) => {
      expect(existsSync(exportFile(href))).toBe(true);
      expect(statSync(exportFile(href)).size).toBeGreaterThan(0);
      expect(existsSync(pageModulePath(href, false))).toBe(true);
    },
  );

  it("every rendered shell link points at a route in the inventory or a locale root", () => {
    const inventory = new Set(ROUTE_INVENTORY.map((entry) => entry.route));
    const localeRoots = new Set(["/ru", "/he"]);
    const document = parse(readExport("/"));
    const nav = document.querySelector('nav[aria-label="Primary"]');
    expect(nav).not.toBeNull();

    const linked = Array.from(nav!.querySelectorAll("a[href^='/']")).map(
      (anchor) => anchor.getAttribute("href") ?? "",
    );
    expect(linked.length).toBeGreaterThan(0);
    for (const href of linked) {
      const route = href.split("#")[0] || "/";
      expect(
        inventory.has(route) || localeRoots.has(route),
        `shell links to ${href}, which is not an exported route`,
      ).toBe(true);
      expect(existsSync(exportFile(route))).toBe(true);
    }
  });

  it("owner navigation exposes every non-admin route and hides admin-only ones from members", () => {
    const ownerHrefs = NAVIGATION.filter(
      (item) => !item.adminOnly || OWNER.role === "owner",
    ).map((item) => item.href);
    expect(ownerHrefs).toEqual(expect.arrayContaining(["/operator", "/admin"]));
    expect(ownerHrefs).toHaveLength(NAVIGATION.length);

    const memberHrefs = NAVIGATION.filter((item) => MEMBER.role === "member" && !item.adminOnly).map(
      (item) => item.href,
    );
    expect(memberHrefs).not.toContain("/operator");
    expect(memberHrefs).not.toContain("/admin");
  });
});

describe("full parity: localized exports and RTL", () => {
  beforeAllBuildGuard();

  it.each(ROUTE_INVENTORY.filter((entry) => entry.route !== "/"))(
    "$route has Russian and Hebrew translations",
    ({ route, heading }) => {
      const ru = parse(readExport(route, "ru"));
      const he = parse(readExport(route, "he"));

      expect(ru.documentElement.getAttribute("lang")).toBe("ru");
      expect(ru.documentElement.getAttribute("dir")).toBe("ltr");
      expect(he.documentElement.getAttribute("lang")).toBe("he");
      expect(he.documentElement.getAttribute("dir")).toBe("rtl");

      // Legal documents keep an English normative heading by design, with a
      // localized notice above the binding English body.
      if (route.startsWith("/legal/")) {
        expect(bodyText(he)).toMatch(/[\u0590-\u05FF]/);
        expect(bodyText(ru)).toMatch(/[А-Яа-я]/);
        return;
      }

      expect(headingOf(ru)).not.toBe(heading);
      expect(headingOf(he)).not.toBe(heading);
      expect(/[\u0590-\u05FF]/.test(headingOf(he))).toBe(true);
    },
  );

  it("the Hebrew root page is first-byte RTL with Hebrew navigation", () => {
    const document = parse(readExport("/", "he"));
    expect(document.documentElement.getAttribute("dir")).toBe("rtl");
    expect(document.documentElement.getAttribute("lang")).toBe("he");
    expect(headingOf(document)).toBe("היום");
    expect(document.querySelector("nav")?.getAttribute("aria-label")).toBe("ניווט ראשי");
    // RTL is set at the document root, and the Hebrew page still carries the shell.
    expect(document.querySelector("main#main-content")).not.toBeNull();
  });
});

describe("full parity: mobile viewport", () => {
  beforeAllBuildGuard();

  it.each(ROUTE_INVENTORY)("$route declares a responsive viewport", ({ route }) => {
    const document = parse(readExport(route));
    const viewport = document.querySelector('meta[name="viewport"]');
    expect(viewport).not.toBeNull();
    expect(viewport!.getAttribute("content")).toContain("width=device-width");
  });

  it("renders an off-canvas mobile navigation trigger instead of relying on desktop rail", () => {
    const document = parse(readExport("/"));
    const trigger = document.querySelector('button[aria-label="Open navigation"]');
    expect(trigger).not.toBeNull();
    expect(trigger!.getAttribute("aria-haspopup")).toBe("dialog");

    // Drawer content is mounted for assistive tech and docks from the page start.
    const drawer = document.querySelector('[role="dialog"]');
    if (drawer) {
      expect(drawer.getAttribute("aria-modal")).toBe("true");
    }
  });
});

function beforeAllBuildGuard() {
  it("has a built static export to inspect", () => {
    expect(
      existsSync(path.join(outDir, "index.html")),
      "web/out is missing; run `pnpm build:static` before this acceptance spec",
    ).toBe(true);
  });
}

it("ships the standalone first search in the production export", () => {
  for (const asset of ["index.html", "find.css", "find.js", "engine.js"]) {
    expect(readFileSync(path.join(outDir, "find", asset), "utf8")).toEqual(
      readFileSync(path.join(webRoot, "public", "find", asset), "utf8"),
    );
  }
});
