import { rmSync } from "node:fs";
import { pathToFileURL } from "node:url";

export function cleanOut(outDir = new URL("../out/", import.meta.url)) {
  rmSync(outDir, { recursive: true, force: true });
}

const isMain = process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url;

if (isMain) {
  const target = process.argv[2];
  cleanOut(target ? pathToFileURL(target) : undefined);
}
