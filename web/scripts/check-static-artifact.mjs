import { existsSync, readFileSync, statSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const HEADING = "Hireex web toolchain";

function toDirectoryUrl(directory) {
  if (directory instanceof URL) {
    return directory.href.endsWith("/") ? directory : new URL(`${directory.href}/`);
  }
  return pathToFileURL(`${resolve(directory)}/`);
}

export function checkStaticArtifact(outDir, apiBase = "/api") {
  const errors = [];
  const indexUrl = new URL("index.html", toDirectoryUrl(outDir));

  if (!existsSync(indexUrl)) {
    return { ok: false, errors: [`missing index.html at ${indexUrl.pathname}`] };
  }
  if (statSync(indexUrl).size === 0) {
    return { ok: false, errors: [`empty index.html at ${indexUrl.pathname}`] };
  }

  const html = readFileSync(indexUrl, "utf8");
  if (!html.includes(HEADING)) {
    errors.push(`index.html does not contain "${HEADING}"`);
  }

  const escapedBase = apiBase.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const apiPattern = new RegExp(`<code[^>]*>\\s*${escapedBase}\\s*</code>`);
  if (!apiPattern.test(html)) {
    errors.push(`index.html does not contain the ${apiBase} API base`);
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
