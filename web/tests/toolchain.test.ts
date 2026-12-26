import { spawnSync } from "node:child_process";
import {
  cpSync,
  existsSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { afterEach, describe, expect, it, vi } from "vitest";

const webRoot = join(dirname(fileURLToPath(import.meta.url)), "..");

function read(relativePath: string): string {
  return readFileSync(join(webRoot, relativePath), "utf8");
}

const tempDirs: string[] = [];

function makeTempDir(): string {
  const directory = mkdtempSync(join(tmpdir(), "hireex-static-"));
  tempDirs.push(directory);
  return directory;
}

function runNode(script: string, args: string[]) {
  return spawnSync(process.execPath, [script, ...args], {
    cwd: webRoot,
    encoding: "utf8",
  });
}

function indexHtml(locale: "en" | "ru" | "he" = "en"): string {
  const fontPreloads = [
    "/fonts/hireex/jetbrains-mono-latin.woff2",
    "/fonts/hireex/geist-latin.woff2",
    "/fonts/hireex/instrument-serif-latin.woff2",
  ].map((href) =>
    `<link rel="preload" href="${href}" as="font" type="font/woff2" crossorigin="">`,
  ).join("");
  if (locale === "ru") {
    return [
      `<!DOCTYPE html><html lang="ru" dir="ltr"><head><title>Hireex — поиск работы</title>${fontPreloads}</head><body>`,
      '<a href="#main-content">Перейти к содержимому</a>',
      '<nav aria-label="Основная навигация"><a href="/ru">Сегодня</a></nav>',
      "<span>Уведомления</span></body></html>",
    ].join("");
  }
  if (locale === "he") {
    return [
      `<!DOCTYPE html><html lang="he" dir="rtl"><head><title>Hireex — חיפוש עבודה</title>${fontPreloads}</head><body>`,
      '<a href="#main-content">דלג לתוכן</a>',
      '<nav aria-label="ניווט ראשי"><a href="/he">היום</a></nav>',
      "<span>התראות</span></body></html>",
    ].join("");
  }
  return [
    "<!DOCTYPE html><html><head><title>Hireex</title>",
    fontPreloads,
    '<script>localStorage.getItem("hireex.theme")</script></head><body>',
    '<a href="#main-content">Skip to content</a>',
    '<nav aria-label="Primary"><a href="/">Today</a></nav>',
    "</body></html>",
  ].join("");
}

afterEach(() => {
  for (const directory of tempDirs.splice(0)) {
    rmSync(directory, { recursive: true, force: true });
  }
  vi.unstubAllEnvs();
});

describe("frontend toolchain", () => {
  it("test_frontend_scripts_exist", () => {
    const manifest = JSON.parse(read("package.json")) as {
      scripts?: Record<string, string>;
      engines?: Record<string, string>;
    };

    expect(manifest.scripts).toMatchObject({
      dev: "next dev",
      build: "next build",
      "build:static": "node scripts/build-static.mjs",
      typecheck: "next typegen && tsc --noEmit",
      lint: "eslint .",
      test: "node --test scripts/live-search.test.mjs scripts/assistant-*.test.mjs && vitest run --config vitest.config.mts",
      "test:e2e": "pnpm build:static && playwright test",
    });
    expect(manifest.engines?.node).toBe(">=22");

    expect(existsSync(join(webRoot, "scripts/build-static.mjs"))).toBe(true);
    expect(existsSync(join(webRoot, "scripts/check-static-artifact.mjs"))).toBe(true);
    expect(existsSync(join(webRoot, "scripts/clean-out.mjs"))).toBe(true);
  });

  it("test_node_version_file_matches_engine", () => {
    expect(read(".nvmrc").trim()).toBe("22");
  });

  it("test_declared_node_engine_covers_cn_requirement", () => {
    const manifest = JSON.parse(read("package.json")) as {
      engines?: Record<string, string>;
    };
    const cnManifest = JSON.parse(read("node_modules/cn/package.json")) as {
      engines?: Record<string, string>;
    };
    const minimum = (range: string | undefined, label: string): number => {
      const match = /^>=\s*(\d+)/.exec(range ?? "");
      expect(match, `${label} must declare a >=<major> Node range`).not.toBeNull();
      return Number(match![1]);
    };

    const declared = minimum(manifest.engines?.node, "package.json engines.node");
    const required = minimum(cnManifest.engines?.node, "cn engines.node");
    expect(
      declared,
      `package.json declares Node >=${declared} but cn requires >=${required}`,
    ).toBeGreaterThanOrEqual(required);
  });

  it("test_dependencies_are_pinned_and_lock_resolves_shadcn", () => {
    const manifest = JSON.parse(read("package.json")) as {
      dependencies?: Record<string, string>;
      devDependencies?: Record<string, string>;
    };

    expect(manifest.dependencies).toMatchObject({
      next: "16.5.0",
      react: "19.3.1",
      "react-dom": "19.3.1",
    });
    expect(manifest.devDependencies).toMatchObject({
      shadcn: "4.23.1",
      vitest: "5.1.2",
      "@playwright/test": "1.65.2",
      typescript: "5.9.3",
      tailwindcss: "4.3.5",
      "eslint-config-next": "16.5.0",
    });

    for (const section of [manifest.dependencies, manifest.devDependencies]) {
      for (const [name, version] of Object.entries(section ?? {})) {
        expect(version, `${name} must be pinned exactly`).toMatch(/^\d+\.\d+\.\d+$/);
      }
    }

    const lock = read("pnpm-lock.yaml");
    expect(lock).toContain("shadcn@4.23.1");
    expect(lock).not.toContain("shadcn@4.24.1");
  });

  it("test_static_export_configuration", async () => {
    vi.stubEnv("NEXT_OUTPUT", "export");
    vi.resetModules();
    const exported = (await import("../next.config")).default;
    expect(exported.output).toBe("export");
    expect(exported.images?.unoptimized).toBe(true);

    vi.stubEnv("NEXT_OUTPUT", "");
    vi.resetModules();
    const conditional = (await import("../next.config")).default;
    expect(conditional.output).toBeUndefined();
    expect(conditional.images?.unoptimized).toBe(true);

    const tsconfig = JSON.parse(read("tsconfig.json")) as { include?: string[] };
    expect(tsconfig.include).toEqual(
      expect.arrayContaining(["**/*.mts", "**/*.cts"]),
    );

    expect(existsSync(join(webRoot, "app/(en)/layout.tsx"))).toBe(true);
    expect(existsSync(join(webRoot, "app/(en)/page.tsx"))).toBe(true);
    expect(existsSync(join(webRoot, "app/(localized)/[lang]/layout.tsx"))).toBe(true);
    expect(existsSync(join(webRoot, "app/(localized)/[lang]/page.tsx"))).toBe(true);
    expect(existsSync(join(webRoot, "messages/en.json"))).toBe(true);
    expect(existsSync(join(webRoot, "messages/ru.json"))).toBe(true);
    expect(existsSync(join(webRoot, "messages/he.json"))).toBe(true);
    expect(existsSync(join(webRoot, "vitest.config.mts"))).toBe(true);
    expect(existsSync(join(webRoot, "AGENTS.md"))).toBe(true);
  });

  it("test_api_base_defaults_to_static_api", async () => {
    delete process.env.NEXT_PUBLIC_API_BASE;
    vi.resetModules();
    const defaults = await import("../lib/api-base");
    expect(defaults.API_BASE).toBe("/api");

    vi.stubEnv("NEXT_PUBLIC_API_BASE", "/custom-base");
    vi.resetModules();
    const configured = await import("../lib/api-base");
    expect(configured.API_BASE).toBe("/custom-base");
  });

  it("test_output_mode_label_matches_next_output", async () => {
    const { outputModeLabel } = await import("../lib/output-mode");
    expect(outputModeLabel("export")).toBe("static export");
    expect(outputModeLabel(undefined)).toBe("server build");
    expect(outputModeLabel("")).toBe("server build");
  });

  it("test_static_build_path_and_artifact_check", () => {
    const cleanOut = join(webRoot, "scripts/clean-out.mjs");
    const checkArtifact = join(webRoot, "scripts/check-static-artifact.mjs");

    const staleOut = makeTempDir();
    writeFileSync(join(staleOut, "stale.txt"), "stale");
    const cleaned = runNode(cleanOut, [staleOut]);
    expect(cleaned.status).toBe(0);
    expect(existsSync(staleOut)).toBe(false);

    const missing = runNode(checkArtifact, [makeTempDir()]);
    expect(missing.status).toBe(1);
    expect(`${missing.stdout}${missing.stderr}`).toContain("index.html");

    const wrongShell = makeTempDir();
    writeFileSync(join(wrongShell, "index.html"), "<html><head><title>Hireex</title></head></html>");
    const wrong = runNode(checkArtifact, [wrongShell]);
    expect(wrong.status).toBe(1);
    expect(`${wrong.stdout}${wrong.stderr}`).toContain("aria-label=\"Primary\"");

    const valid = makeTempDir();
    writeFileSync(join(valid, "index.html"), indexHtml());
    writeFileSync(join(valid, "ru.html"), indexHtml("ru"));
    writeFileSync(join(valid, "he.html"), indexHtml("he"));
    writeFileSync(
      join(valid, "404.html"),
      '<!DOCTYPE html><html lang="en"><head><title>Hireex — Page not found</title></head><body><h1>Page not found</h1></body></html>',
    );
    cpSync(join(webRoot, "public/fonts/hireex"), join(valid, "fonts/hireex"), { recursive: true });
    cpSync(join(webRoot, "public/find"), join(valid, "find"), { recursive: true });
    const passed = runNode(checkArtifact, [valid]);
    expect(passed.status).toBe(0);

    const notice = join(valid, "fonts/hireex/Geist-OFL.txt");
    const noticeBytes = readFileSync(notice);
    noticeBytes[0] ^= 1;
    writeFileSync(notice, noticeBytes);
    const corrupt = runNode(checkArtifact, [valid]);
    expect(corrupt.status).toBe(1);
    expect(corrupt.stderr).toContain("fonts/hireex/Geist-OFL.txt differs from the source file");

    const missingEditions = makeTempDir();
    writeFileSync(join(missingEditions, "index.html"), indexHtml());
    const incomplete = runNode(checkArtifact, [missingEditions]);
    expect(incomplete.status).toBe(1);
    expect(`${incomplete.stdout}${incomplete.stderr}`).toContain("ru.html");
  });
});
