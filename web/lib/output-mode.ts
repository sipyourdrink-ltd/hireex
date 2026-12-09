export function outputModeLabel(nextOutput: string | undefined): string {
  return nextOutput === "export" ? "static export" : "server build";
}
