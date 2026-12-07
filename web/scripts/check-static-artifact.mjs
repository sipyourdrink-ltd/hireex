import { existsSync, readFileSync, statSync } from "node:fs";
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
      "Недоступно в этой сборке",
    ],
  },
  {
    name: "he.html",
    markers: ['lang="he"', 'dir="rtl"', 'aria-label="ניווט ראשי"', "לא זמין בבנייה הזו"],
  },
];

function toDirectoryUrl(directory) {
  if (directory instanceof URL) {
    return directory.href.endsWith("/") ? directory : new URL(`${directory.href}/`);
  }
  return pathToFileURL(`${resolve(directory)}/`);
}

export function checkStaticArtifact(outDir) {
  const errors = [];
  const directory = toDirectoryUrl(outDir);
  const indexUrl = new URL("index.html", directory);

  if (!existsSync(indexUrl)) {
    return { ok: false, errors: [`missing index.html at ${indexUrl.pathname}`] };
  }
  if (statSync(indexUrl).size === 0) {
    return { ok: false, errors: [`empty index.html at ${indexUrl.pathname}`] };
  }

  const html = readFileSync(indexUrl, "utf8");
  for (const marker of REQUIRED_MARKERS) {
    if (!html.includes(marker)) {
      errors.push(`index.html does not contain "${marker}"`);
    }
  }

  const notFoundUrl = new URL("404.html", directory);
  if (!existsSync(notFoundUrl)) {
    errors.push(`missing 404.html at ${notFoundUrl.pathname}`);
  } else {
    const notFound = readFileSync(notFoundUrl, "utf8");
    for (const marker of ["Page not found", "Hireex"]) {
      if (!notFound.includes(marker)) {
        errors.push(`404.html does not contain "${marker}"`);
      }
    }
  }

  for (const artifact of LOCALIZED_ARTIFACTS) {
    const url = new URL(artifact.name, directory);
    if (!existsSync(url)) {
      errors.push(`missing ${artifact.name} at ${url.pathname}`);
      continue;
    }
    if (statSync(url).size === 0) {
      errors.push(`empty ${artifact.name} at ${url.pathname}`);
      continue;
    }
    const localized = readFileSync(url, "utf8");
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
