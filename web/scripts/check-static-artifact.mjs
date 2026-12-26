import { lstatSync, readdirSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import { JSDOM } from "jsdom";

const REQUIRED_MARKERS = [
  "<title>Hireex",
  'aria-label="Primary"',
  "Skip to content",
  "hireex.theme",
];

const LOCALIZED_ARTIFACTS = [
  {
    name: "ru.html",
    markers: [
      'lang="ru"',
      'dir="ltr"',
      'aria-label="Основная навигация"',
      "Уведомления",
    ],
  },
  {
    name: "he.html",
    markers: ['lang="he"', 'dir="rtl"', 'aria-label="ניווט ראשי"', "התראות"],
  },
];
const REQUIRED_HTML = new Set(["index.html", "404.html", ...LOCALIZED_ARTIFACTS.map(({ name }) => name)]);

const LATIN_FONT_HREFS = [
  "/fonts/hireex/jetbrains-mono-latin.woff2",
  "/fonts/hireex/geist-latin.woff2",
  "/fonts/hireex/instrument-serif-latin.woff2",
];
const FONT_DIRECTORY = "fonts/hireex";
const FONT_SOURCE = new URL(`../public/${FONT_DIRECTORY}/`, import.meta.url);
const FONT_ASSETS = [
  "Geist-OFL.txt",
  "Instrument-Serif-OFL.txt",
  "JetBrains-Mono-OFL.txt",
  "geist-cyrillic-extended.woff2",
  "geist-cyrillic.woff2",
  "geist-latin-extended.woff2",
  "geist-latin.woff2",
  "geist-vietnamese.woff2",
  "instrument-serif-latin-extended.woff2",
  "instrument-serif-latin.woff2",
  "jetbrains-mono-cyrillic-extended.woff2",
  "jetbrains-mono-cyrillic.woff2",
  "jetbrains-mono-greek.woff2",
  "jetbrains-mono-latin-extended.woff2",
  "jetbrains-mono-latin.woff2",
  "jetbrains-mono-vietnamese.woff2",
];
const ERROR_PAGES = new Set(["404.html", "_not-found.html"]);

function toDirectoryUrl(directory) {
  if (directory instanceof URL) {
    return directory.href.endsWith("/") ? directory : new URL(`${directory.href}/`);
  }
  return pathToFileURL(`${resolve(directory)}/`);
}

function readArtifact(url, name, errors, encoding = "utf8") {
  try {
    return readFileSync(url, encoding);
  } catch (error) {
    if (error.code === "ENOENT") {
      errors.push(`missing ${name} at ${url.pathname}`);
    } else {
      errors.push(`unable to read ${name} at ${url.pathname}: ${error.code ?? "read failed"}`);
    }
    return null;
  }
}

function checkFontPreloads(html, name, errors) {
  // The portable page also opens from a folder, without Next or app fonts.
  const expected = ERROR_PAGES.has(name) || name === "find/index.html" ? [] : LATIN_FONT_HREFS;
  const counts = new Map(expected.map((href) => [href, 0]));
  const { window } = new JSDOM(html);
  const { document } = window;
  try {
    for (const link of document.querySelectorAll('link[rel~="preload" i]')) {
      const href = link.getAttribute("href");
      const as = link.getAttribute("as")?.toLowerCase();
      if (as !== "font" && !href?.startsWith("/fonts/hireex/")) {
        continue;
      }
      if (!counts.has(href)) {
        errors.push(`${name}: unexpected font preload ${JSON.stringify(href)}`);
        continue;
      }
      counts.set(href, counts.get(href) + 1);
      if (!document.head.contains(link)) {
        errors.push(`${name}: font preload ${href} must be in <head>`);
      }
      if (as !== "font" || link.getAttribute("type") !== "font/woff2") {
        errors.push(`${name}: font preload ${href} requires as="font" and type="font/woff2"`);
      }
      const crossOrigin = link.getAttribute("crossorigin")?.toLowerCase();
      if (crossOrigin !== "" && crossOrigin !== "anonymous") {
        errors.push(`${name}: font preload ${href} requires an explicit anonymous CORS attribute`);
      }
    }
    for (const [href, count] of counts) {
      if (count !== 1) {
        errors.push(`${name}: expected one font preload for ${href}, found ${count}`);
      }
    }
  } finally {
    window.close();
  }
}

function checkExportedFontAssets(directory, entries, errors) {
  for (const name of ["fonts", FONT_DIRECTORY]) {
    if (!entries.get(name)?.isDirectory()) {
      errors.push(`${name}: expected a regular export directory`);
      return;
    }
  }
  for (const file of FONT_ASSETS) {
    const name = `${FONT_DIRECTORY}/${file}`;
    const url = new URL(name, directory);
    if (!entries.get(name)?.isFile()) {
      errors.push(`missing regular export file ${name} at ${url.pathname}`);
      continue;
    }
    const exported = readArtifact(url, name, errors, null);
    const source = readArtifact(new URL(file, FONT_SOURCE), `source ${name}`, errors, null);
    if (exported !== null && source !== null && !exported.equals(source)) {
      errors.push(`${name} differs from the source file`);
    }
  }
}

function listExportEntries(directory, errors) {
  // A trailing slash would make lstat follow an export root symlink.
  const root = resolve(fileURLToPath(directory));
  const entries = new Map();
  const directories = [""];
  try {
    if (!lstatSync(root).isDirectory()) {
      errors.push(`export root at ${directory.pathname} must be a regular directory`);
      return null;
    }
    while (directories.length > 0) {
      const parent = directories.pop();
      for (const entry of readdirSync(join(root, parent), { withFileTypes: true })) {
        const name = parent ? `${parent}/${entry.name}` : entry.name;
        entries.set(name, entry);
        if (entry.isDirectory()) {
          directories.push(name);
        }
      }
    }
  } catch (error) {
    errors.push(`unable to list export entries at ${directory.pathname}: ${error.code ?? "read failed"}`);
    return null;
  }
  return { root, entries };
}

function readRequiredPage(directory, name, entries, errors) {
  const url = new URL(name, directory);
  const entry = entries.get(name);
  if (entry === undefined) {
    errors.push(`missing ${name} at ${url.pathname}`);
    return null;
  }
  if (!entry.isFile()) {
    errors.push(`${name}: expected a regular export file`);
    return null;
  }
  return readArtifact(url, name, errors);
}

function checkOtherExportEntries(root, entries, errors) {
  for (const name of [...entries.keys()].sort()) {
    const entry = entries.get(name);
    if (REQUIRED_HTML.has(name) || entry.isDirectory()) {
      continue;
    }
    if (!entry.isFile()) {
      errors.push(`${name}: expected a regular export file or directory`);
      continue;
    }
    if (name.endsWith(".html")) {
      const html = readArtifact(pathToFileURL(join(root, name)), name, errors);
      if (html !== null) {
        checkFontPreloads(html, name, errors);
      }
    }
  }
}

export function checkStaticArtifact(outDir) {
  const errors = [];
  const directory = toDirectoryUrl(outDir);
  const indexUrl = new URL("index.html", directory);

  const inventory = listExportEntries(directory, errors);
  if (inventory === null) {
    return { ok: false, errors };
  }
  const { root, entries } = inventory;
  const html = readRequiredPage(directory, "index.html", entries, errors);
  if (html === null) {
    return { ok: false, errors };
  }
  if (html.length === 0) {
    return { ok: false, errors: [`empty index.html at ${indexUrl.pathname}`] };
  }

  for (const marker of REQUIRED_MARKERS) {
    if (!html.includes(marker)) {
      errors.push(`index.html does not contain "${marker}"`);
    }
  }
  checkFontPreloads(html, "index.html", errors);

  const notFound = readRequiredPage(directory, "404.html", entries, errors);
  if (notFound !== null) {
    for (const marker of ["Page not found", "Hireex"]) {
      if (!notFound.includes(marker)) {
        errors.push(`404.html does not contain "${marker}"`);
      }
    }
    checkFontPreloads(notFound, "404.html", errors);
  }

  for (const artifact of LOCALIZED_ARTIFACTS) {
    const localized = readRequiredPage(directory, artifact.name, entries, errors);
    if (localized === null) {
      continue;
    }
    if (localized.length === 0) {
      errors.push(`empty ${artifact.name} at ${new URL(artifact.name, directory).pathname}`);
      continue;
    }
    for (const marker of artifact.markers) {
      if (!localized.includes(marker)) {
        errors.push(`${artifact.name} does not contain "${marker}"`);
      }
    }
    checkFontPreloads(localized, artifact.name, errors);
  }

  if (entries.has("find")) {
    for (const file of ["index.html", "engine.js", "find.js", "find.css"]) {
      const name = "find/" + file;
      if (!entries.get(name)?.isFile()) {
        errors.push("missing regular export file " + name);
        continue;
      }
      const exported = readArtifact(new URL(name, directory), name, errors);
      const source = readArtifact(new URL("../public/" + name, import.meta.url), name, errors);
      if (exported !== source) errors.push(name + " differs from the portable search");
    }
  }
  checkOtherExportEntries(root, entries, errors);
  checkExportedFontAssets(directory, entries, errors);
  return { ok: errors.length === 0, errors, indexPath: indexUrl.pathname };
}

const isMain = process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url;

if (isMain) {
  const outDir = process.argv[2] ?? new URL("../out/", import.meta.url);
  const result = checkStaticArtifact(outDir);
  if (result.ok) {
    console.log(`Static artifact verified: ${result.indexPath}`);
  } else {
    for (const error of result.errors) {
      console.error(`Static artifact check failed: ${error}`);
    }
    process.exit(1);
  }
}
