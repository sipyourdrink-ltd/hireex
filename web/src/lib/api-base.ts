/**
 * Configurable API base URL resolver and path joiner.
 *
 * Reads build-time `NEXT_PUBLIC_API_BASE`, defaulting to `""` so non-lite
 * deployments keep same-origin root paths (with a local `next dev` convenience
 * fallback on localhost:3000 -> http://localhost:8000 when unset).
 *
 * When the base is `/api` (or ends with `/api`), paths that already begin with
 * `/api/` (such as `/api/local-models/...`) are not double-prefixed.
 */
export function getApiBase(explicitBase?: string): string {
  if (explicitBase !== undefined) {
    return explicitBase.trim().replace(/\/+$/, "");
  }
  const configured = process.env.NEXT_PUBLIC_API_BASE;
  if (configured !== undefined) {
    return configured.trim().replace(/\/+$/, "");
  }
  if (
    process.env.NODE_ENV === "development" &&
    typeof window !== "undefined" &&
    window.location
  ) {
    const { hostname, port } = window.location;
    // Local dev (`make front` / `next dev` on localhost:3000) talks to the API on :8000.
    if (
      (hostname === "localhost" || hostname === "127.0.0.1") &&
      port === "3000"
    ) {
      return "http://localhost:8000";
    }
  }
  return "";
}

export function buildApiUrl(path: string, explicitBase?: string): string {
  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  const base = getApiBase(explicitBase);
  if (!base) {
    return normalizedPath;
  }
  if (
    base.endsWith("/api") &&
    (normalizedPath === "/api" || normalizedPath.startsWith("/api/"))
  ) {
    return `${base}${normalizedPath.slice(4)}`;
  }
  return `${base}${normalizedPath}`;
}
