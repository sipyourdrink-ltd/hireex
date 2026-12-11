import { readFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { cn } from "@/lib/utils";

const webRoot = join(dirname(fileURLToPath(import.meta.url)), "..");

const css = readFileSync(join(webRoot, "app/globals.css"), "utf8");

type Decl = { property: string; value: string };
type Rule = { selector: string; declarations: Decl[]; conditions: string[] };

function parseCss(source: string): Rule[] {
  const clean = source.replace(/\/\*[\s\S]*?\*\//g, "");
  const rules: Rule[] = [];
  const stack: { prelude: string; declarations: Decl[] }[] = [];
  let buffer = "";

  for (const char of clean) {
    if (char === "{") {
      stack.push({ prelude: buffer.trim(), declarations: [] });
      buffer = "";
    } else if (char === "}") {
      const frame = stack.pop();
      if (frame && frame.declarations.length > 0) {
        rules.push({
          selector: frame.prelude,
          declarations: frame.declarations,
          conditions: stack.map((entry) => entry.prelude),
        });
      }
      buffer = "";
    } else if (char === ";") {
      const frame = stack[stack.length - 1];
      if (frame) {
        const separator = buffer.indexOf(":");
        if (separator > 0) {
          frame.declarations.push({
            property: buffer.slice(0, separator).trim(),
            value: buffer.slice(separator + 1).trim(),
          });
        }
      }
      buffer = "";
    } else {
      buffer += char;
    }
  }

  return rules;
}

const rules = parseCss(css);

function varsFor(selector: string, sourceRules = rules): Map<string, string> {
  const map = new Map<string, string>();
  for (const rule of sourceRules) {
    if (rule.selector !== selector || rule.conditions.length > 0) continue;
    for (const declaration of rule.declarations) {
      if (declaration.property.startsWith("--")) {
        map.set(declaration.property.slice(2), declaration.value.replace(/\s*!important$/, ""));
      }
    }
  }
  return map;
}

function rulesMatching(pattern: RegExp): Rule[] {
  return rules.filter((rule) => pattern.test(rule.selector));
}

function ruleWith(pattern: RegExp): Rule | undefined {
  return rules.find((rule) => pattern.test(rule.selector) && rule.declarations.length > 0);
}

function declaration(rule: Rule | undefined, property: string): string | undefined {
  return rule?.declarations.find((entry) => entry.property === property)?.value;
}

function hasDecl(rule: Rule | undefined, property: string): boolean {
  return rule?.declarations.some((entry) => entry.property === property) ?? false;
}

function resolve(value: string, vars: Map<string, string>): string {
  let current = value;
  for (let pass = 0; pass < 8; pass += 1) {
    const next = current.replace(
      /var\((--[\w-]+)(?:,\s*([^()]*))?\)/g,
      (_match, name: string, fallback: string | undefined) =>
        vars.get(name.replace(/^--/, "")) ?? fallback ?? `var(${name})`,
    );
    if (next === current) return current;
    current = next;
  }
  return current;
}

type Rgb = [number, number, number];

function parseColor(input: string): Rgb | null {
  const value = input.trim().toLowerCase();
  if (value === "white") return [1, 1, 1];
  if (value === "black") return [0, 0, 0];

  const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/.exec(value);
  if (hex) {
    const digits = hex[1].length === 3 ? hex[1].replace(/(.)/g, "$1$1") : hex[1];
    return [
      parseInt(digits.slice(0, 2), 16) / 255,
      parseInt(digits.slice(2, 4), 16) / 255,
      parseInt(digits.slice(4, 6), 16) / 255,
    ];
  }

  const fn = /^(oklch|oklab|rgb)\(([^)]+)\)$/.exec(value);
  if (!fn) return null;
  const parts = fn[2]
    .replace("/", " ")
    .split(/[\s,]+/)
    .filter(Boolean);

  if (fn[1] === "rgb") {
    if (parts.length < 3) return null;
    return [
      Number.parseFloat(parts[0]) / 255,
      Number.parseFloat(parts[1]) / 255,
      Number.parseFloat(parts[2]) / 255,
    ];
  }

  if (parts.length < 3) return null;
  const lightness = Number.parseFloat(parts[0]);
  if (fn[1] === "oklab") {
    return oklabToSrgb(lightness, Number.parseFloat(parts[1]), Number.parseFloat(parts[2]));
  }
  const chroma = Number.parseFloat(parts[1]);
  const hue = (Number.parseFloat(parts[2]) * Math.PI) / 180;
  return oklabToSrgb(lightness, chroma * Math.cos(hue), chroma * Math.sin(hue));
}

// CSS Color 4 OKLab → linear sRGB → gamma-encoded sRGB, computed here rather than
// borrowed from a library so the test cannot inherit the token generator's mistakes.
function oklabToSrgb(lightness: number, a: number, b: number): Rgb {
  const lPrime = lightness + 0.3963377774 * a + 0.2158037573 * b;
  const mPrime = lightness - 0.1055613458 * a - 0.0638541728 * b;
  const sPrime = lightness - 0.0894841775 * a - 1.291485548 * b;
  const l = lPrime ** 3;
  const m = mPrime ** 3;
  const s = sPrime ** 3;
  const linear: Rgb = [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ];
  return linear.map((channel) => {
    const clamped = Math.min(Math.max(channel, 0), 1);
    return clamped <= 0.0031308 ? 12.92 * clamped : 1.055 * clamped ** (1 / 2.4) - 0.055;
  }) as Rgb;
}

function relativeLuminance([r, g, b]: Rgb): number {
  const linear = (channel: number) =>
    channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
  return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b);
}

function contrast(fg: string, bg: string): number {
  const foreground = parseColor(fg);
  const background = parseColor(bg);
  if (!foreground) throw new Error(`cannot parse foreground colour: ${fg}`);
  if (!background) throw new Error(`cannot parse background colour: ${bg}`);
  const high = relativeLuminance(foreground);
  const low = relativeLuminance(background);
  return (Math.max(high, low) + 0.05) / (Math.min(high, low) + 0.05);
}

function pairRatio(foreground: string, background: string, vars: Map<string, string>): number {
  return contrast(resolve(`var(--${foreground})`, vars), resolve(`var(--${background})`, vars));
}

function tokenColor(token: string, vars: Map<string, string>): string {
  return resolve(`var(--${token})`, vars);
}

function hslSaturation([r, g, b]: Rgb): number {
  const high = Math.max(r, g, b);
  const low = Math.min(r, g, b);
  if (high === low) return 0;
  const lightness = (high + low) / 2;
  return (high - low) / (1 - Math.abs(2 * lightness - 1));
}

function shadowValues(source: string): string[] {
  const clean = source.replace(/\/\*[\s\S]*?\*\//g, "");
  const values: string[] = [];
  for (const match of clean.matchAll(/(?:box-shadow|--shadow-[a-z-]+)\s*:\s*([^;]+);/g)) {
    values.push(match[1].trim());
  }
  return values;
}

function isGlowShadow(value: string): boolean {
  const layers = value.split(/,(?![^(]*\))/);
  return layers.some((layer) => {
    const colorMatch = /(?:oklch|oklab|rgb|hsl)\([^)]*\)|#[0-9a-f]{3,8}/i.exec(layer);
    if (!colorMatch) return false;
    const rgb = parseColor(colorMatch[0]);
    if (!rgb || hslSaturation(rgb) <= 0.2) return false;
    const lengths = layer.replace(colorMatch[0], " ").match(/-?\d*\.?\d+(?:px|rem|em)?/g) ?? [];
    const blurToken = lengths[2];
    if (!blurToken) return false;
    const blur = Number.parseFloat(blurToken) * (blurToken.endsWith("em") ? 16 : 1);
    return blur >= 20;
  });
}

const SHADCN_COLOR_TOKENS = [
  "background",
  "foreground",
  "card",
  "card-foreground",
  "popover",
  "popover-foreground",
  "primary",
  "primary-foreground",
  "secondary",
  "secondary-foreground",
  "muted",
  "muted-foreground",
  "accent",
  "accent-foreground",
  "destructive",
  "border",
  "input",
  "ring",
  "chart-1",
  "chart-2",
  "chart-3",
  "chart-4",
  "chart-5",
  "sidebar",
  "sidebar-foreground",
  "sidebar-primary",
  "sidebar-primary-foreground",
  "sidebar-accent",
  "sidebar-accent-foreground",
  "sidebar-border",
  "sidebar-ring",
] as const;

const CUSTOM_COLOR_TOKENS = [
  "destructive-foreground",
  "divider",
  "placeholder-foreground",
  "state-hover-surface",
  "state-hover-foreground",
  "state-hover-border",
  "state-active-surface",
  "state-active-foreground",
  "state-active-border",
  "state-disabled-surface",
  "state-disabled-foreground",
  "state-disabled-border",
  "state-loading-surface",
  "state-loading-foreground",
  "state-empty-surface",
  "state-empty-foreground",
  "state-error-surface",
  "state-error-foreground",
  "state-error-border",
  "state-success-surface",
  "state-success-foreground",
  "state-success-border",
  "state-focus-ring",
] as const;

const TEXT_PAIRS: [string, string][] = [
  ["foreground", "background"],
  ["card-foreground", "card"],
  ["popover-foreground", "popover"],
  ["primary-foreground", "primary"],
  ["primary-foreground", "primary-hover"],
  ["syd-accent-text", "card"],
  ["secondary-foreground", "secondary"],
  ["muted-foreground", "muted"],
  ["accent-foreground", "accent"],
  ["destructive", "background"],
  ["destructive-foreground", "destructive"],
  ["placeholder-foreground", "background"],
  ["placeholder-foreground", "card"],
  ["placeholder-foreground", "muted"],
  ["state-hover-foreground", "state-hover-surface"],
  ["state-active-foreground", "state-active-surface"],
  ["state-disabled-foreground", "state-disabled-surface"],
  ["state-loading-foreground", "state-loading-surface"],
  ["state-empty-foreground", "state-empty-surface"],
  ["state-error-foreground", "state-error-surface"],
  ["state-success-foreground", "state-success-surface"],
  ["sidebar-foreground", "sidebar"],
  ["sidebar-primary-foreground", "sidebar-primary"],
  ["sidebar-accent-foreground", "sidebar-accent"],
];

const BOUNDARY_PAIRS: [string, string][] = [
  ["input", "background"],
  ["input", "card"],
  ["ring", "background"],
  ["ring", "card"],
  ["state-focus-ring", "background"],
  ["state-focus-ring", "card"],
  ["border", "background"],
  ["border", "card"],
  ["state-error-border", "state-error-surface"],
  ["state-success-border", "state-success-surface"],
  ["state-disabled-border", "state-disabled-surface"],
  ["state-active-border", "state-active-surface"],
  ["chart-5", "background"],
  ["chart-4", "card"],
  ["chart-5", "card"],
  ["sidebar-border", "sidebar"],
];

const canonicalRules = parseCss(readFileSync(join(webRoot, "app/syd-tokens.css"), "utf8"));
const canonicalRoot = varsFor(":root", canonicalRules);
const canonicalHireex = varsFor(':root[data-product="hireex"]', canonicalRules);
const lightVars = new Map([...canonicalRoot, ...canonicalHireex, ...varsFor(":root")]);
const darkVars = new Map([
  ...canonicalRoot,
  ...varsFor(':root[data-theme="dark"]', canonicalRules),
  ...canonicalHireex,
  ...varsFor(':root[data-product="hireex"][data-theme="dark"]', canonicalRules),
  ...varsFor(".dark"),
]);
const themeVars = varsFor("@theme inline");

describe("design tokens", () => {
  it("test_canonical_design_pin_and_consumer", () => {
    const ref = "6fc2824ee2a0f10e662e13043b34c9e994757d0c";
    const upstreamIndexHash = "bd71b19f6770f228d28c151103dee038e4fa5bcca7f77e9dd0ef8af7d8be7057";
    const canonicalCopies: Record<string, { upstream: string; sha256: string; bytes: number }> = {
      "web/app/syd-tokens.css": {
        upstream: "v1/tokens/syd-tokens.css",
        sha256: "f4ea1567e5baa5a0e14f8114d18de16bbb07ec040ee0f39d14e77abbd6f96c1a", bytes: 6861,
      },
      "web/design/hireex/favicon.svg": {
        upstream: "v1/banners/hireex/favicon.svg",
        sha256: "f41ddad4c6ddfb47d1be7acaa43273308bfc43cc22b2ae58d10b7dd67380e31a", bytes: 648,
      },
      "web/design/hireex/header-dark.svg": {
        upstream: "v1/banners/hireex/header-dark.svg",
        sha256: "54bf3679d178556dbd9e57c48b421d609270f8988eb27225ef14b34386de5492", bytes: 22562,
      },
      "web/design/hireex/header-light.svg": {
        upstream: "v1/banners/hireex/header-light.svg",
        sha256: "c23a459f71cd7b901017b45c8e4bd393a465be67fca279ae48ef5271a2ecaf45", bytes: 22571,
      },
    };
    const paths = ["hireex/favicon.svg", "hireex/header-dark.svg", "hireex/header-light.svg"];
    const lock = JSON.parse(readFileSync(join(webRoot, "design/design.lock.json"), "utf8"));
    expect(lock.schemaVersion).toBe(2);
    expect(lock.source).toBe("sipyourdrink-ltd/design");
    expect(lock.ref).toBe(ref);
    expect(Object.keys(lock.files).sort()).toEqual([...Object.keys(canonicalCopies), "web/design/INDEX.json"].sort());

    const indexBytes = readFileSync(join(webRoot, "design/INDEX.json"));
    const index = JSON.parse(indexBytes.toString("utf8"));
    expect(index.schemaVersion).toBe(2);
    expect(index.consumer).toBe("hireex-web");
    expect(index.upstream).toMatchObject({
      repository: lock.source, ref, path: "v1/banners/INDEX.json",
      sha256: upstreamIndexHash, count: 141, generatedBy: "scripts/build_banners.py",
    });
    expect(index.derivation).toEqual({ method: "exact-path-allowlist", paths });
    expect(index.count).toBe(3);
    expect(index.files.map((entry: { path: string }) => entry.path)).toEqual(paths);
    expect(new Set(index.files.map((entry: { path: string }) => entry.path)).size).toBe(3);
    expect(lock.files["web/design/INDEX.json"]).toMatchObject({
      kind: "derived-index", upstream: "v1/banners/INDEX.json",
      upstreamSha256: upstreamIndexHash,
      sha256: createHash("sha256").update(indexBytes).digest("hex"),
      derivation: { method: "exact-path-allowlist", paths },
    });
    expect(lock.files["web/design/INDEX.json"].sha256).not.toBe(upstreamIndexHash);

    for (const [name, canonical] of Object.entries(canonicalCopies)) {
      const bytes = readFileSync(join(webRoot, name.slice("web/".length)));
      const hash = createHash("sha256").update(bytes).digest("hex");
      expect(hash, name).toBe(canonical.sha256);
      expect(bytes.length, name).toBe(canonical.bytes);
      expect(lock.files[name]).toMatchObject({
        kind: "upstream-copy", upstream: canonical.upstream,
        sha256: canonical.sha256, upstreamSha256: canonical.sha256,
      });
      if (name.includes("/hireex/")) {
        const indexed = index.files.find((entry: { path: string }) =>
          entry.path === canonical.upstream.replace("v1/banners/", ""));
        expect(indexed).toMatchObject({
          sha256: canonical.sha256, bytes: canonical.bytes,
          size: name.endsWith("favicon.svg") ? "32x32" : "1280x320",
        });
        expect(indexed.alt).toEqual(expect.any(String));
      }
    }
    expect(css).toContain('@import "./syd-tokens.css"');
    for (const file of ["app/(en)/layout.tsx", "app/(localized)/[lang]/layout.tsx", "app/global-not-found.tsx"]) {
      const root = readFileSync(join(webRoot, file), "utf8");
      expect(root).toContain('data-product="hireex" data-theme="light"');
    }
  });

  it("test_canonical_hireex_palette_resolves_exact_semantic_roles", () => {
    for (const [vars, expected] of [
      [lightVars, { background: "#FFFFFF", card: "#F5F7F9", foreground: "#1F242B",
        "muted-foreground": "#5E646B", primary: "#A85B1E", "primary-hover": "#7F4212",
        input: "#82878C", ring: "#1F242B" }],
      [darkVars, { background: "#0D1117", card: "#151A20", foreground: "#E4E8ED",
        "muted-foreground": "#A5ABB4", primary: "#D9A441", input: "#646970", ring: "#E4E8ED" }],
    ] as const) {
      for (const [token, color] of Object.entries(expected)) {
        expect(tokenColor(token, vars), token).toBe(color);
      }
    }
    expect(resolve("var(--radius)", lightVars)).toBe("6px");
  });

  it("test_shell_page_tracks_allow_internal_scrolling_without_page_overflow", () => {
    const page = ruleWith(/^\.shell-page$/);
    expect(declaration(page, "grid-template-columns")).toBe("minmax(0, 1fr)");
  });

  it("test_jobs_workbench_uses_styled_controls_and_segmented_views", () => {
    const source = readFileSync(join(webRoot, "components/jobs-page.tsx"), "utf8");
    expect(source).toContain('className="shell-page jobs-workbench"');
    expect(source).toContain("jobs-filter-form");
    expect(source).toContain("jobs-view-switch");
    expect(ruleWith(/^\.jobs-filter-form$/)).toBeDefined();
    expect(rulesMatching(/\.jobs-view-switch(?:\s|,|$)/).length).toBeGreaterThan(0);
  });

  it("test_jobs_overflow_guards_keep_table_inside_viewport", () => {
    // The Jobs workbench is a wide grid inside .shell-main (flex:1 min-width:0
    // in app-shell). Every ancestor between the shell and the table must also
    // allow shrinking below its content's intrinsic width, or the fixed-layout
    // table (default 950px) and the 5-col filter form inflate the page and clip
    // off-screen on the right.
    const workbench = ruleWith(/^\.jobs-workbench$/);
    expect(workbench, ".jobs-workbench must exist").toBeDefined();
    expect(declaration(workbench, "min-width")).toBe("0");
    expect(declaration(workbench, "width")).toBe("100%");
    expect(declaration(workbench, "max-inline-size")).toBe("none");

    // Grid children default to min-width:auto (content size). Forcing the
    // workbench grid item to shrink is what lets the table scroll inside
    // .jobs-grid-scroll instead of pushing the page wider.
    expect(
      rules.some(
        (rule) =>
          /(?:^|,)\s*\.jobs-workbench\s*>/.test(rule.selector) &&
          declaration(rule, "min-width") === "0",
      ),
      ".jobs-workbench grid items must shrink below content width",
    ).toBe(true);

    const gridScroll = ruleWith(/^\.jobs-grid-scroll$/);
    expect(gridScroll, ".jobs-grid-scroll must exist").toBeDefined();
    expect(declaration(gridScroll, "max-inline-size")).toBe("100%");
    expect(declaration(gridScroll, "overflow-x")).toMatch(/auto/);

    const filterRules = rulesMatching(/^\.jobs-filter-form$/);
    const columns = filterRules
      .map((rule) => declaration(rule, "grid-template-columns") ?? "")
      .filter(Boolean)
      .join(" | ");
    // No fixed-minimum 5-col row may survive into 768–1100px widths: at e.g.
    // 900px the 5 columns need ~960px, so the row overflows the viewport.
    expect(
      columns,
      `filter form must use fluid/auto-fit columns at mid widths, got: ${columns}`,
    ).toMatch(/auto-fit|minmax\(min\(100%/);
    expect(columns).not.toContain("minmax(240px");
  });

  it("test_jobs_table_sticky_header_and_keyboard_scroll_region", () => {
    const source = readFileSync(join(webRoot, "components/jobs-table.tsx"), "utf8");
    const grid = readFileSync(join(webRoot, "components/reui/data-grid/data-grid-table.tsx"), "utf8");
    // Jobs supplies the sticky option; the rendered-header and focus behaviour
    // is also covered by jobs-table.test.tsx across the actual composition.
    expect(source).toContain("headerSticky: true");
    expect(source).toContain("<DataGridTableHead>");
    expect(grid).toContain("tableLayout?.headerSticky");
    expect(source).toContain("sticky top-0 z-10");
    expect(source).toMatch(/data-testid="jobs-grid-scroll"[^>]*tabIndex=\{0\}/s);
  });

  it("test_every_state_has_visible_styles", () => {
    const base = ruleWith(/^\.control(\s|,|$)/);
    expect(base, "a base .control rule must exist").toBeDefined();
    expect(hasDecl(base, "color")).toBe(true);
    expect(hasDecl(base, "background") || hasDecl(base, "background-color")).toBe(true);
    expect(hasDecl(base, "border") || hasDecl(base, "border-width")).toBe(true);

    const hover = ruleWith(/^\.control.*:hover$/);
    expect(hover, "hover needs a visible rule").toBeDefined();
    expect(hasDecl(hover, "background") || hasDecl(hover, "background-color")).toBe(true);
    expect(declaration(hover, "opacity")).toBeUndefined();
    for (const excluded of [".loading", ".success", ".error", ":disabled", "[aria-disabled"]) {
      expect(hover!.selector, `hover must exclude ${excluded}`).toContain(excluded);
    }
    expect(hover!.selector).toContain(":not(");
    expect(
      hover!.selector,
      "guarded hover must use :where so it does not outrank :active",
    ).toContain(":where(");
    expect(hover!.selector).not.toMatch(/\.control:not\(/);
    expect(
      rules.filter((rule) => /\.control:hover$/.test(rule.selector)),
      "no unguarded .control:hover rule may exist",
    ).toEqual([]);

    const activeIndex = rules.indexOf(ruleWith(/^\.control:active$/)!);
    expect(activeIndex, ":active must follow the guarded hover rule").toBeGreaterThan(
      rules.indexOf(hover!),
    );

    const focus = ruleWith(/\.control:focus-visible/);
    expect(focus, "focus-visible needs a visible rule").toBeDefined();
    const outline = declaration(focus, "outline") ?? "";
    expect(outline, "focus must paint an outline").toMatch(/\d+px/);
    expect(outline).not.toBe("none");
    expect(declaration(focus, "outline-color") ?? outline).toContain("state-focus-ring");

    const active = ruleWith(/\.control:active/);
    expect(active, "active needs a visible rule").toBeDefined();
    expect(hasDecl(active, "background") || hasDecl(active, "background-color")).toBe(true);

    const disabled = ruleWith(/^\.control:disabled\s*,/);
    expect(disabled, "disabled needs a visible rule").toBeDefined();
    expect(
      hasDecl(disabled, "background") ||
        hasDecl(disabled, "background-color") ||
        hasDecl(disabled, "color"),
    ).toBe(true);
    expect(
      declaration(disabled, "border-style"),
      "disabled must differ by border style, not only colour",
    ).toBe("dashed");

    const loading = rulesMatching(/\.loading|\[aria-busy="true"\]/).find((rule) =>
      rule.declarations.some((entry) => entry.property === "animation"),
    );
    expect(loading, "loading needs an animated rule scoped to a loading state").toBeDefined();
    const loadingSurface = rules.find((rule) =>
      rule.declarations.some((entry) => entry.property === "cursor" && entry.value === "progress"),
    );
    expect(loadingSurface, "loading surface/cursor rule must exist").toBeDefined();
    for (const part of loadingSurface!.selector.split(",")) {
      const selector = part.trim();
      expect(selector).toMatch(/^(\.loading|\.control|button)/);
      if (selector.includes("[aria-busy")) {
        expect(
          selector,
          "aria-busy may only colour .control or button, not arbitrary containers",
        ).toMatch(/^(\.control|button)/);
      }
    }

    const spinnerRules = rules.filter(
      (rule) =>
        rule.selector.includes("::before") &&
        rule.declarations.some((entry) => entry.property === "content"),
    );
    expect(spinnerRules.length).toBeGreaterThan(0);
    for (const rule of spinnerRules) {
      for (const part of rule.selector.split(",")) {
        expect(
          part.trim(),
          "busy spinner may only attach to .control or button",
        ).toMatch(/^(\.control|button)/);
      }
    }

    for (const [name, pattern] of [
      ["empty", /\.empty-state/],
      ["error", /\.error\b|\[aria-invalid="true"\]/],
      ["success", /\.success\b/],
    ] as const) {
      const state = ruleWith(pattern);
      expect(state, `${name} needs a visible rule`).toBeDefined();
      expect(
        hasDecl(state, "color") && (hasDecl(state, "background") || hasDecl(state, "background-color")),
        `${name} must set both text and surface colours`,
      ).toBe(true);
    }
  });

  it("test_light_and_dark_themes_are_independently_defined", () => {
    for (const token of [...SHADCN_COLOR_TOKENS, ...CUSTOM_COLOR_TOKENS]) {
      expect(lightVars.has(token), `light theme is missing --${token}`).toBe(true);
      expect(darkVars.has(token), `dark theme is missing --${token}`).toBe(true);
    }

    expect(lightVars.get("radius")).toBeDefined();

    const redefined = [
      "background",
      "foreground",
      "card",
      "popover",
      "primary",
      "secondary",
      "muted",
      "accent",
      "destructive",
      "border",
      "input",
      "ring",
      "state-hover-surface",
      "state-error-surface",
      "state-success-surface",
    ];
    for (const token of redefined) {
      // Shared aliases resolve to different canonical colours per theme.
      const light = tokenColor(token, lightVars);
      const dark = tokenColor(token, darkVars);
      expect(varsFor(".dark").has(token), token + " must be declared in .dark").toBe(true);
      expect(parseColor(dark), token + " must resolve to a colour").not.toBeNull();
      expect(dark, token + " must differ between themes").not.toBe(light);
    }

    for (const [name, value] of lightVars) {
      expect(value, `--${name} must not reference itself`).not.toContain(`var(--${name})`);
    }
    for (const [name, value] of darkVars) {
      expect(value, `--${name} must not reference itself`).not.toContain(`var(--${name})`);
    }
  });

  it("test_contrast_contract_is_met_in_both_themes", () => {
    for (const [theme, vars] of [
      ["light", lightVars],
      ["dark", darkVars],
    ] as const) {
      for (const [foreground, background] of TEXT_PAIRS) {
        const ratio = pairRatio(foreground, background, vars);
        expect(
          ratio,
          `${theme} --${foreground} on --${background} is ${ratio.toFixed(2)}:1, needs 4.5:1`,
        ).toBeGreaterThanOrEqual(4.5);
      }
      for (const [foreground, background] of BOUNDARY_PAIRS) {
        const ratio = pairRatio(foreground, background, vars);
        expect(
          ratio,
          `${theme} --${foreground} on --${background} is ${ratio.toFixed(2)}:1, needs 3:1`,
        ).toBeGreaterThanOrEqual(3);
      }
    }
  });

  it("test_reduced_motion_disables_loading_animation", () => {
    const reduced = rules.filter((rule) =>
      rule.conditions.some((condition) => /prefers-reduced-motion:\s*reduce/.test(condition)),
    );
    expect(reduced.length, "a prefers-reduced-motion: reduce block is required").toBeGreaterThan(0);

    const normalize = (value: string) => value.replace(/\s*!important$/, "");
    const stopsIteration = reduced.some((rule) =>
      rule.declarations.some(
        (entry) =>
          entry.property === "animation-iteration-count" && normalize(entry.value) === "1",
      ),
    );
    expect(stopsIteration, "reduced motion must stop repeated animation").toBe(true);

    const stopsLoading = reduced.some(
      (rule) =>
        /\.loading|\[aria-busy="true"\]/.test(rule.selector) &&
        rule.declarations.some(
          (entry) => entry.property === "animation" && normalize(entry.value) === "none",
        ),
    );
    expect(stopsLoading, "reduced motion must remove the loading animation").toBe(true);
  });

  it("test_no_gradient_glow_or_idle_animation", () => {
    const withoutComments = css.replace(/\/\*[\s\S]*?\*\//g, "");
    expect(withoutComments).not.toMatch(/(linear|radial|conic)-gradient/i);
    expect(withoutComments).not.toMatch(/text-shadow/i);
    expect(withoutComments).not.toMatch(/filter:\s*[^;]*(blur|drop-shadow)/i);
    for (const value of shadowValues(css)) {
      expect(isGlowShadow(value), `glow-shaped shadow is banned: ${value}`).toBe(false);
    }

    const animated = rules.filter((rule) =>
      rule.declarations.some(
        (entry) => entry.property === "animation" || entry.property === "animation-name",
      ),
    );
    expect(animated.length, "the loading state must be the only animated rule").toBeGreaterThan(0);
    for (const rule of animated) {
      expect(rule.selector, `idle animation on ${rule.selector}`).toMatch(
        /\.loading|\[aria-busy="true"\]/,
      );
    }

    const infinite = rules.filter((rule) =>
      rule.declarations.some(
        (entry) =>
          (entry.property === "animation" || entry.property === "animation-iteration-count") &&
          entry.value.includes("infinite"),
      ),
    );
    for (const rule of infinite) {
      expect(rule.selector, `infinite loop allowed only for loading, not ${rule.selector}`).toMatch(
        /\.loading|\[aria-busy="true"\]/,
      );
    }

    const keyframes = rules.filter((rule) =>
      rule.conditions.some((condition) => condition.startsWith("@keyframes")),
    );
    const names = new Set(
      keyframes
        .flatMap((rule) => rule.conditions)
        .filter((condition) => condition.startsWith("@keyframes"))
        .map((condition) => condition.replace("@keyframes", "").trim()),
    );
    expect([...names].sort()).toEqual(["loading-spin"]);
  });

  it("test_density_and_spacing_follow_touch_contract", () => {
    const spacing = [...lightVars.entries()].filter(([name]) => /^space-\d+$/.test(name));
    expect(spacing.length, "a 4/8 spacing scale is required").toBeGreaterThanOrEqual(4);
    for (const [name, value] of spacing) {
      const px = /^(\d+)px$/.exec(value);
      expect(px, `--${name} must be a pixel step, got ${value}`).not.toBeNull();
      expect(Number(px![1]) % 4, `--${name} must sit on a 4px grid`).toBe(0);
    }
    const steps = new Set(spacing.map(([, value]) => value));
    expect(steps.has("4px")).toBe(true);
    expect(steps.has("8px")).toBe(true);

    const base = ruleWith(/^\.control$/);
    expect(
      base?.declarations.some((entry) => entry.value.includes("var(--tap-target)")),
      ".control must consume --tap-target",
    ).toBe(true);

    const comfortableHeight = Number.parseInt(lightVars.get("control-height") ?? "", 10);
    expect(comfortableHeight).toBeGreaterThanOrEqual(40);
    expect(lightVars.get("row-gap")).toBe("8px");

    const comfortable = rules.find(
      (rule) => rule.selector === '[data-density="comfortable"]' && rule.conditions.length === 0,
    );
    expect(comfortable, 'an explicit [data-density="comfortable"] block is required').toBeDefined();
    expect(declaration(comfortable, "--control-height")).toBe("40px");
    expect(declaration(comfortable, "--row-gap")).toBe("8px");

    const compact = rules.find(
      (rule) => rule.selector === '[data-density="compact"]' && rule.conditions.length === 0,
    );
    expect(compact, 'a [data-density="compact"] block is required').toBeDefined();
    const compactHeight = Number.parseInt(declaration(compact, "--control-height") ?? "", 10);
    expect(compactHeight).toBeGreaterThan(0);
    expect(compactHeight).toBeLessThan(comfortableHeight);
    expect(declaration(compact, "--row-gap")).toBe("4px");

    const coarse = rules.filter((rule) =>
      rule.conditions.some((condition) => /pointer:\s*coarse/.test(condition)),
    );
    const coarseHeight = Math.max(
      ...coarse
        .map((rule) => Number.parseInt(declaration(rule, "--control-height") ?? "0", 10))
        .filter((value) => Number.isFinite(value)),
    );
    expect(coarseHeight, "coarse pointers need a 44px touch target").toBeGreaterThanOrEqual(44);

    const coarseComfortable = rules.find(
      (rule) =>
        rule.selector === '[data-density="comfortable"]' &&
        rule.conditions.some((condition) => /pointer:\s*coarse/.test(condition)),
    );
    expect(
      coarseComfortable,
      'coarse media must name [data-density="comfortable"] explicitly',
    ).toBeDefined();
    expect(declaration(coarseComfortable, "--control-height")).toBe("44px");
    expect(declaration(coarseComfortable, "--tap-target")).toBe("44px");
  });

  it("test_system_font_has_one_literal_source", () => {
    const source = lightVars.get("app-font-sans");
    expect(source, "--app-font-sans must be the literal source").toBeDefined();
    expect(source).toContain("system-ui");
    expect(source).not.toContain("var(");

    expect(lightVars.get("font-sans")).toBe("var(--app-font-sans)");
    expect(lightVars.get("font-heading")).toBe("var(--app-font-sans)");
    expect(themeVars.get("font-sans")).toBe("var(--app-font-sans)");
    expect(themeVars.get("font-heading")).toBe("var(--app-font-sans)");
  });

  it("test_elevation_is_allowed_but_glow_is_rejected", () => {
    expect(lightVars.get("shadow-raised"), "light elevation token").toBeDefined();
    expect(darkVars.get("shadow-raised"), "dark elevation token").toBeDefined();
    expect(isGlowShadow("0 1px 3px oklch(0 0 0 / 0.2)"), "normal elevation is allowed").toBe(false);
    expect(isGlowShadow("0 0 24px oklch(0.6 0.2 200)"), "a chromatic halo is glow").toBe(true);
    for (const value of shadowValues(css)) {
      expect(isGlowShadow(value), `glow-shaped shadow is banned: ${value}`).toBe(false);
    }
  });

  it("test_theme_mappings_are_bijective", () => {
    const semantic = new Set<string>([...SHADCN_COLOR_TOKENS, ...CUSTOM_COLOR_TOKENS]);
    const colorMappings = new Map<string, string>();
    for (const [name, value] of themeVars) {
      if (name.startsWith("color-")) colorMappings.set(name.slice("color-".length), value);
    }

    for (const token of semantic) {
      expect(colorMappings.has(token), `@theme is missing --color-${token}`).toBe(true);
      const value = colorMappings.get(token)!;
      const alias = /^var\(--([\w-]+)\)$/.exec(value.trim());
      expect(alias, `--color-${token} must alias a token, got ${value}`).not.toBeNull();
      const target = alias![1];
      expect(lightVars.has(target), `--color-${token} -> --${target} missing in light`).toBe(true);
      expect(darkVars.has(target), `--color-${token} -> --${target} missing in dark`).toBe(true);
    }

    for (const token of colorMappings.keys()) {
      expect(semantic.has(token), `--color-${token} maps no semantic token`).toBe(true);
    }

    for (const fontKey of ["font-sans", "font-heading"]) {
      expect(themeVars.get(fontKey), `@theme is missing --${fontKey}`).toBe("var(--app-font-sans)");
    }
  });

  it("test_chart_ramp_has_non_text_contrast_and_separation", () => {
    for (const [theme, vars] of [
      ["light", lightVars],
      ["dark", darkVars],
    ] as const) {
      const charts = ["chart-1", "chart-2", "chart-3", "chart-4", "chart-5"];
      for (const token of charts) {
        const ratio = pairRatio(token, "background", vars);
        expect(
          ratio,
          `${theme} --${token} on --background is ${ratio.toFixed(2)}:1, needs 3:1`,
        ).toBeGreaterThanOrEqual(3);
      }
      for (const token of charts) {
        const ratio = pairRatio(token, "card", vars);
        expect(
          ratio,
          `${theme} --${token} on --card is ${ratio.toFixed(2)}:1, needs 3:1`,
        ).toBeGreaterThanOrEqual(3);
      }
      for (let index = 0; index < charts.length - 1; index += 1) {
        const ratio = contrast(
          tokenColor(charts[index], vars),
          tokenColor(charts[index + 1], vars),
        );
        expect(
          ratio,
          `${theme} ${charts[index]} vs ${charts[index + 1]} is ${ratio.toFixed(2)}:1, needs 1.3:1`,
        ).toBeGreaterThanOrEqual(1.3);
      }
    }
  });

  it("test_invalid_input_keeps_normal_text_and_divider_is_decorative", () => {
    const invalid = ruleWith(/^\[aria-invalid="true"\]$/);
    expect(invalid, "[aria-invalid] needs its own rule").toBeDefined();
    expect(declaration(invalid, "color")).toBe("var(--foreground)");
    expect(declaration(invalid, "background")).toBe("var(--background)");
    expect(declaration(invalid, "border-color")).toBe("var(--state-error-border)");

    const error = ruleWith(/^\.error$/);
    expect(declaration(error, "color")).toBe("var(--state-error-foreground)");
    expect(declaration(error, "background")).toBe("var(--state-error-surface)");

    const universal = ruleWith(/^\*$/);
    expect(declaration(universal, "border-color")).toBe("var(--divider)");
  });

  it("test_cn_merges_classes_and_conditionals", () => {
    expect(cn("p-2", "p-4")).toBe("p-4");
    expect(
      cn("text-sm", false && "hidden", [
        "font-medium",
        { "text-muted-foreground": true, "opacity-50": false },
      ]),
    ).toBe("text-sm font-medium text-muted-foreground");
    expect(cn(undefined, null, "")).toBe("");
    expect(cn("rounded-lg", "rounded-md")).toBe("rounded-md");
  });

  it("espresso palette has explicit light and dark token blocks with the four supplied colours", () => {
    const lightEspresso = varsFor(':root[data-palette="espresso"]');
    const darkEspresso = varsFor('.dark[data-palette="espresso"]');
    for (const vars of [lightEspresso, darkEspresso]) {
      for (const token of [...SHADCN_COLOR_TOKENS, ...CUSTOM_COLOR_TOKENS]) {
        expect(vars.has(token), `espresso missing --${token}`).toBe(true);
      }
    }
    const joinedLight = [...lightEspresso.values()].join(" ");
    const joinedDark = [...darkEspresso.values()].join(" ");
    for (const hex of ["#222831", "#393e46", "#948979", "#dfd0b8"]) {
      expect(`${joinedLight} ${joinedDark}`.toLowerCase()).toContain(hex);
    }
    for (const [foreground, background] of TEXT_PAIRS) {
      expect(pairRatio(foreground, background, lightEspresso), `espresso light ${foreground}/${background}`).toBeGreaterThanOrEqual(4.5);
      expect(pairRatio(foreground, background, darkEspresso), `espresso dark ${foreground}/${background}`).toBeGreaterThanOrEqual(4.5);
    }
    for (const [foreground, background] of BOUNDARY_PAIRS) {
      expect(pairRatio(foreground, background, lightEspresso), `espresso light boundary ${foreground}/${background}`).toBeGreaterThanOrEqual(3);
      expect(pairRatio(foreground, background, darkEspresso), `espresso dark boundary ${foreground}/${background}`).toBeGreaterThanOrEqual(3);
    }
  });

  it("keeps rail text readable on the ground shell-refinement paints it with", () => {
    // shell-refinement.css sets `.shell-root .app-rail { background: var(--background) }`,
    // so the rail's text and muted group headers sit on --background, not on --sidebar.
    const refinement = readFileSync(join(webRoot, "components/shell-refinement.css"), "utf8");
    expect(refinement).toMatch(/\.shell-root \.app-rail[^{]*\{\s*background: var\(--background\)/);
    for (const selector of [':root[data-palette="espresso"]', '.dark[data-palette="espresso"]']) {
      const vars = varsFor(selector);
      for (const fg of ["sidebar-foreground", "muted-foreground"]) {
        expect(pairRatio(fg, "background", vars), `${selector} ${fg}/background`).toBeGreaterThanOrEqual(4.5);
      }
    }
  });

  it("keeps the active tab readable in Espresso dark", () => {
    expect(css).toContain('.dark[data-palette="espresso"] .jobs-view-switch [role="tab"]:is([aria-selected="true"], :hover)');
    expect(css).toContain("color: var(--foreground)");
    expect(pairRatio("foreground", "background", varsFor('.dark[data-palette="espresso"]'))).toBeGreaterThan(4.5);
  });

});