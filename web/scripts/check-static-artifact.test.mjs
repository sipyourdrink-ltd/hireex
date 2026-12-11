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

function fixture(t) {
  const directory = fs.mkdtempSync(join(tmpdir(), "hireex-artifact-"));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  for (const [name, content] of Object.entries(CONTENTS)) {
    fs.writeFileSync(join(directory, name), content);
  }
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

test("valid artifacts are read without a filesystem preflight", (t) => {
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
