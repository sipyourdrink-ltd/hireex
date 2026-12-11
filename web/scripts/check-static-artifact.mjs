import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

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

function toDirectoryUrl(directory) {
  if (directory instanceof URL) {
    return directory.href.endsWith("/") ? directory : new URL(`${directory.href}/`);
  }
  return pathToFileURL(`${resolve(directory)}/`);
}

function readArtifact(url, name, errors) {
  try {
    return readFileSync(url, "utf8");
  } catch (error) {
    if (error.code === "ENOENT") {
      errors.push(`missing ${name} at ${url.pathname}`);
    } else {
      errors.push(`unable to read ${name} at ${url.pathname}: ${error.code ?? "read failed"}`);
    }
    return null;
  }
}

export function checkStaticArtifact(outDir) {
  const errors = [];
  const directory = toDirectoryUrl(outDir);
  const indexUrl = new URL("index.html", directory);

  const html = readArtifact(indexUrl, "index.html", errors);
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

  const notFoundUrl = new URL("404.html", directory);
  const notFound = readArtifact(notFoundUrl, "404.html", errors);
  if (notFound !== null) {
    for (const marker of ["Page not found", "Hireex"]) {
      if (!notFound.includes(marker)) {
        errors.push(`404.html does not contain "${marker}"`);
      }
    }
  }

  for (const artifact of LOCALIZED_ARTIFACTS) {
    const url = new URL(artifact.name, directory);
    const localized = readArtifact(url, artifact.name, errors);
    if (localized === null) {
      continue;
    }
    if (localized.length === 0) {
      errors.push(`empty ${artifact.name} at ${url.pathname}`);
      continue;
    }
    for (const marker of artifact.markers) {
      if (!localized.includes(marker)) {
        errors.push(`${artifact.name} does not contain "${marker}"`);
      }
    }
  }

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
