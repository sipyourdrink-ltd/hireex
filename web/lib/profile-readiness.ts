import { API_BASE } from "@/lib/api-base";

export type ProfileReadiness = "loading" | "ready" | "missing" | "unavailable";

// The onboarding draft GET deliberately omits the committed profile. Use the
// existing authenticated profile snapshot, not initialized/ready/sample_data.
// Mirror the scoring service's explicit-profile requirement; keep only the
// readiness enum in UI state, never the candidate profile itself.
export function profileReadiness(body: unknown): Exclude<ProfileReadiness, "loading"> {
  if (!body || typeof body !== "object") return "unavailable";
  const { version, profile } = body as { version?: unknown; profile?: unknown };
  if (typeof version !== "number" || !Number.isSafeInteger(version) || version < 0 || !profile || typeof profile !== "object" || Array.isArray(profile)) {
    return "unavailable";
  }
  if (version === 0) return "missing";
  const fields = profile as Record<string, unknown>;
  const textKeys = ["full_name", "headline", "seniority", "summary"];
  const listKeys = ["role_titles", "locations", "work_modes", "skills", "dealbreakers"];
  let hasContent = false;
  for (const key of textKeys) {
    const value = fields[key];
    if (value === undefined || value === null) continue;
    if (typeof value !== "string") return "unavailable";
    hasContent ||= value.trim().length > 0;
  }
  for (const key of listKeys) {
    const value = fields[key];
    if (value === undefined) continue;
    if (!Array.isArray(value) || value.some((item) => typeof item !== "string")) return "unavailable";
    hasContent ||= value.some((item: string) => item.trim().length > 0);
  }
  for (const key of ["salary", "equity"]) {
    const value = fields[key];
    if (value === undefined || value === null) continue;
    if (typeof value !== "object" || Array.isArray(value)) return "unavailable";
    const record = value as Record<string, unknown>;
    const amount = key === "salary" ? record.minimum : record.minimum_percent;
    if (typeof amount !== "number" || !Number.isFinite(amount) || (key === "salary" ? amount <= 0 : amount < 0 || amount > 100)) return "unavailable";
    hasContent = true;
  }
  if (hasContent) return "ready";
  // A complete, empty stored snapshot is missing, not an unknown response.
  return [...textKeys, ...listKeys, "salary", "equity"].every((key) => Object.hasOwn(fields, key)) ? "missing" : "unavailable";
}

export async function readProfileReadiness(signal: AbortSignal): Promise<Exclude<ProfileReadiness, "loading">> {
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (signal.aborted) abort();
  else signal.addEventListener("abort", abort, { once: true });
  const timer = setTimeout(abort, 15_000);
  try {
    const response = await fetch(`${API_BASE}/settings/profile`, { cache: "no-store", signal: controller.signal });
    return response.ok ? profileReadiness(await response.json()) : "unavailable";
  } catch {
    return "unavailable";
  } finally {
    clearTimeout(timer);
    signal.removeEventListener("abort", abort);
  }
}
