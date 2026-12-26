import assert from "node:assert/strict";
import fs from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

import { checkStaticArtifact } from "./check-static-artifact.mjs";

const CONTENTS = {
  "index.html": '<title>Hireex</title> aria-label="Primary" Skip to content hireex.theme',
  "404.html": "Hireex Page not found",
  "ru.html": 'lang="ru" dir="ltr" aria-label="Основная навигация" Уведомления',
  "he.html": 'lang="he" dir="rtl" aria-label="ניווט ראשי" התראות',
};

const LATIN_FONT_HREFS = [
  "/fonts/hireex/jetbrains-mono-latin.woff2",
  "/fonts/hireex/geist-latin.woff2",
  "/fonts/hireex/instrument-serif-latin.woff2",
];

const FONT_LINKS = LATIN_FONT_HREFS.map((href) =>
  `<link rel="preload" href="${href}" as="font" type="font/woff2" crossorigin="">`,
).join("");
const FONT_SOURCE = new URL("../public/fonts/hireex/", import.meta.url);
const FONT_FILES = fs.readdirSync(FONT_SOURCE).sort();

function documentHtml(content, { lang = "en", dir = "ltr", head = FONT_LINKS, tail = "" } = {}) {
  return `<!doctype html><html lang="${lang}" dir="${dir}"><head>${head}</head><body>${content}${tail}</body></html>`;
}

function fixture(t) {
  const directory = fs.mkdtempSync(join(tmpdir(), "hireex-artifact-"));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  for (const [name, lang, dir] of [
    ["index.html", "en", "ltr"],
    ["ru.html", "ru", "ltr"],
    ["he.html", "he", "rtl"],
    ["settings.html", "en", "ltr"],
    ["ru/settings.html", "ru", "ltr"],
    ["he/settings.html", "he", "rtl"],
  ]) {
    const path = join(directory, name);
    if (name.includes("/")) {
      fs.mkdirSync(join(directory, lang), { recursive: true });
    }
    fs.writeFileSync(path, documentHtml(CONTENTS[name] ?? "Settings", { lang, dir }));
  }
  fs.writeFileSync(join(directory, "404.html"), documentHtml(CONTENTS["404.html"], { head: "" }));
  fs.writeFileSync(join(directory, "_not-found.html"), documentHtml("Page not found", { head: "" }));
  fs.cpSync(FONT_SOURCE, join(directory, "fonts/hireex"), { recursive: true });
  fs.cpSync(new URL("../public/find/", import.meta.url), join(directory, "find"), { recursive: true });
  return directory;
}

function mockFs(t, name, implementation) {
  t.mock.method(fs, name, implementation);
  syncBuiltinESMExports();
  t.after(() => {
    t.mock.restoreAll();
    syncBuiltinESMExports();
  });
}

test("valid artifacts are read without existsSync or statSync", (t) => {
  const directory = fixture(t);
  const failPreflight = () => {
    throw new Error("artifact checks must use the read result");
  };
  mockFs(t, "existsSync", failPreflight);
  mockFs(t, "statSync", failPreflight);
  assert.equal(checkStaticArtifact(directory).ok, true);
});

for (const name of Object.keys(CONTENTS)) {
  test(`missing ${name} is reported from the read operation`, (t) => {
    const directory = fixture(t);
    const read = fs.readFileSync;
    mockFs(t, "readFileSync", (path, ...args) => {
      if (path.pathname.endsWith(`/${name}`)) {
        throw Object.assign(new Error("file no longer present"), { code: "ENOENT" });
      }
      return read(path, ...args);
    });
    const result = checkStaticArtifact(directory);
    assert.equal(result.ok, false);
    assert.ok(result.errors.some((error) => error.startsWith(`missing ${name} at `)));
  });
}

for (const name of ["index.html", "ru.html", "he.html"]) {
  test(`empty ${name} retains the existing diagnostic`, (t) => {
    const directory = fixture(t);
    fs.writeFileSync(join(directory, name), "");
    const result = checkStaticArtifact(directory);
    assert.equal(result.ok, false);
    assert.ok(result.errors.some((error) => error.startsWith(`empty ${name} at `)));
  });
}

test("unreadable artifact is reported as a failed check", (t) => {
  const directory = fixture(t);
  const read = fs.readFileSync;
  mockFs(t, "readFileSync", (path, ...args) => {
    if (path.pathname.endsWith("/ru.html")) {
      throw Object.assign(new Error("read denied"), { code: "EACCES" });
    }
    return read(path, ...args);
  });
  const result = checkStaticArtifact(directory);
  assert.equal(result.ok, false);
  assert.ok(result.errors.some((error) => error.startsWith("unable to read ru.html at ")));
});

test("missing markers retain the existing diagnostic", (t) => {
  const directory = fixture(t);
  fs.writeFileSync(join(directory, "ru.html"), '<html lang="ru"></html>');
  const result = checkStaticArtifact(directory);
  assert.equal(result.ok, false);
  assert.ok(result.errors.includes('ru.html does not contain "dir="ltr""'));
});

test("checks actual links without counting script text or comments", (t) => {
  const directory = fixture(t);
  const head = `${FONT_LINKS.replaceAll('crossorigin=""', 'crossorigin="anonymous"')}<!--${FONT_LINKS}-->`;
  const tail = `<script type="application/json">${JSON.stringify(FONT_LINKS)}</script>`;
  fs.writeFileSync(join(directory, "ru/settings.html"), documentHtml("Settings", { lang: "ru", head, tail }));
  assert.deepEqual(checkStaticArtifact(directory).errors, []);
});

test("accepts all font and notice copies with EN, RU and HE artifacts", (t) => {
  assert.equal(FONT_FILES.filter((name) => name.endsWith(".woff2")).length, 13);
  assert.equal(FONT_FILES.filter((name) => name.endsWith("-OFL.txt")).length, 3);
  assert.deepEqual(checkStaticArtifact(fixture(t)).errors, []);
});

for (const file of FONT_FILES) {
  const name = `fonts/hireex/${file}`;

  test(`rejects a missing export file ${name}`, (t) => {
    const directory = fixture(t);
    fs.unlinkSync(join(directory, name));
    const result = checkStaticArtifact(directory);
    assert.equal(result.ok, false);
    assert.ok(result.errors.some((error) => error.startsWith(`missing regular export file ${name} at `)));
  });

  test(`rejects a same-size change to ${name}`, (t) => {
    const directory = fixture(t);
    const target = join(directory, name);
    const bytes = fs.readFileSync(target);
    bytes[Math.floor(bytes.length / 2)] ^= 1;
    fs.writeFileSync(target, bytes);
    const result = checkStaticArtifact(directory);
    assert.equal(result.ok, false);
    assert.deepEqual(result.errors, [`${name} differs from the source file`]);
  });
}

test("rejects an export file replaced by a link to its source", { skip: process.platform === "win32" }, (t) => {
  const directory = fixture(t);
  const name = "fonts/hireex/Geist-OFL.txt";
  const target = join(directory, name);
  fs.unlinkSync(target);
  fs.symlinkSync(new URL("Geist-OFL.txt", FONT_SOURCE), target);
  const result = checkStaticArtifact(directory);
  assert.equal(result.ok, false);
  assert.ok(result.errors.some((error) => error.startsWith(`missing regular export file ${name} at `)));
});

test("rejects a symlinked font directory even when its files match", { skip: process.platform === "win32" }, (t) => {
  const directory = fixture(t);
  const target = join(directory, "fonts/hireex");
  fs.rmSync(target, { recursive: true });
  fs.symlinkSync(FONT_SOURCE, target, "dir");
  const result = checkStaticArtifact(directory);
  assert.equal(result.ok, false);
  assert.ok(result.errors.includes("fonts/hireex: expected a regular export directory"));
});

for (const [name, lang, dir] of [
  ["index.html", "en", "ltr"],
  ["ru.html", "ru", "ltr"],
  ["he.html", "he", "rtl"],
  ["404.html", "en", "ltr"],
]) {
  test(`requires a regular export file for ${name}`, { skip: process.platform === "win32" }, (t) => {
    const directory = fixture(t);
    const outside = fs.mkdtempSync(join(tmpdir(), "hireex-linked-page-"));
    t.after(() => fs.rmSync(outside, { recursive: true, force: true }));
    const head = name === "404.html" ? FONT_LINKS : "";
    const target = join(outside, name);
    fs.writeFileSync(target, documentHtml(CONTENTS[name], { lang, dir, head }));
    const exported = join(directory, name);
    fs.unlinkSync(exported);
    fs.symlinkSync(target, exported);
    const result = checkStaticArtifact(directory);
    assert.equal(result.ok, false);
    assert.ok(result.errors.includes(`${name}: expected a regular export file`));
  });
}

test("reports a missing source notice with an intact export copy", (t) => {
  const directory = fixture(t);
  const notice = new URL("Geist-OFL.txt", FONT_SOURCE);
  const read = fs.readFileSync;
  mockFs(t, "readFileSync", (path, ...args) => {
    if (path instanceof URL && path.href === notice.href) {
      throw Object.assign(new Error("source notice no longer present"), { code: "ENOENT" });
    }
    return read(path, ...args);
  });
  const result = checkStaticArtifact(directory);
  assert.equal(result.ok, false);
  assert.ok(result.errors.some((error) => error.startsWith("missing source fonts/hireex/Geist-OFL.txt at ")));
});

for (const [name, options, expected] of [
  ["duplicate links", { head: FONT_LINKS + FONT_LINKS }, /found 2/],
  ["missing links", { head: "" }, /found 0/],
  ["a missing CORS attribute", { head: FONT_LINKS.replace(' crossorigin=""', "") }, /anonymous CORS/],
  ["credentialed CORS", { head: FONT_LINKS.replace('crossorigin=""', 'crossorigin="use-credentials"') }, /anonymous CORS/],
  ["wrong MIME type", { head: FONT_LINKS.replace("font/woff2", "font/woff") }, /type="font\/woff2"/],
  ["wrong destination type", { head: FONT_LINKS.replace('as="font"', 'as="fetch"') }, /as="font"/],
  ["a foreign URL", { head: FONT_LINKS.replace("/fonts/", "https://example.invalid/fonts/") }, /unexpected font preload/],
  ["an extra subset", { head: FONT_LINKS + FONT_LINKS.replaceAll("-latin", "-cyrillic") }, /unexpected font preload/],
  ["a body link", { head: "", tail: FONT_LINKS }, /must be in <head>/],
]) {
  test(`rejects ${name} on a nested localized route`, (t) => {
    const directory = fixture(t);
    fs.writeFileSync(join(directory, "he/settings.html"), documentHtml("Settings", { lang: "he", dir: "rtl", ...options }));
    assert.ok(checkStaticArtifact(directory).errors.some((error) =>
      error.startsWith("he/settings.html:") && expected.test(error),
    ));
  });
}

test("error pages must not carry application font preloads", (t) => {
  const directory = fixture(t);
  fs.writeFileSync(join(directory, "_not-found.html"), documentHtml("Page not found"));
  assert.ok(checkStaticArtifact(directory).errors.some((error) =>
    error.startsWith("_not-found.html:") && error.includes("unexpected font preload"),
  ));
});

test("portable first search exports all four files without importing app fonts", (t) => {
  const dir = fixture(t);
  assert.deepEqual(checkStaticArtifact(dir).errors, []);
  fs.renameSync(join(dir, "find"), join(dir, "elsewhere"));
  assert.ok(checkStaticArtifact(dir).errors.some(error => error.includes("find/index.html")));
  fs.renameSync(join(dir, "elsewhere"), join(dir, "find"));
  fs.unlinkSync(join(dir, "find", "engine.js"));
  assert.ok(checkStaticArtifact(dir).errors.some(error => error.includes("find/engine.js")));
});
