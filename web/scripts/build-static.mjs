import { spawnSync } from "node:child_process";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

import { checkStaticArtifact } from "./check-static-artifact.mjs";
import { cleanOut } from "./clean-out.mjs";

const webRoot = fileURLToPath(new URL("../", import.meta.url));
const outDir = new URL("../out/", import.meta.url);
const nextBin = createRequire(import.meta.url).resolve("next/dist/bin/next");

cleanOut(outDir);

const build = spawnSync(process.execPath, [nextBin, "build"], {
  cwd: webRoot,
  env: {
    ...process.env,
    NEXT_OUTPUT: "export",
    NEXT_PUBLIC_API_BASE: "/api",
  },
  stdio: "inherit",
});

if (build.status !== 0) {
  console.error(`Static build failed with exit status ${build.status ?? "unknown"}.`);
  process.exit(build.status ?? 1);
}

const result = checkStaticArtifact(outDir);
if (!result.ok) {
  for (const error of result.errors) {
    console.error(`Static artifact check failed: ${error}`);
  }
  process.exit(1);
}

console.log(`Static export verified: ${result.indexPath}`);
