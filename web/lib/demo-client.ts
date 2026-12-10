import { API_BASE } from "@/lib/api-base";

const DEMO_TIMEOUT_MS = 8_000;

/**
 * Read-only demo availability probe. This GET can never create an account:
 * the server answers 200 with {available:true} only in demo mode and 404
 * (no demo hint) everywhere else.
 */
export async function getDemoStatus(signal?: AbortSignal): Promise<boolean> {
  const controller = new AbortController();
  const timeoutTimer = setTimeout(() => controller.abort(), DEMO_TIMEOUT_MS);
  const onExternalAbort = () => controller.abort();
  if (signal) {
    if (signal.aborted) {
      controller.abort();
    } else {
      signal.addEventListener("abort", onExternalAbort, { once: true });
    }
  }
  try {
    const response = await fetch(`${API_BASE}/demo/status`, {
      cache: "no-store",
      signal: controller.signal,
    });
    if (response.status === 404) {
      return false;
    }
    if (!response.ok) {
      throw new Error(`demo status responded ${response.status}`);
    }
    const body: unknown = await response.json();
    if (
      typeof body !== "object" ||
      body === null ||
      (body as { available?: unknown }).available !== true
    ) {
      throw new Error("demo status response has no available flag");
    }
    return true;
  } finally {
    clearTimeout(timeoutTimer);
    signal?.removeEventListener("abort", onExternalAbort);
  }
}

/**
 * Create a fresh synthetic demo session. Only ever called after a user click
 * on the demo entry; never on page load. Sends no body and no CSRF header:
 * the server creates the account and issues standard SameSite session
 * cookies; an already-signed-in browser simply rides those cookies.
 */
export async function createDemoSession(): Promise<void> {
  const controller = new AbortController();
  const timeoutTimer = setTimeout(() => controller.abort(), DEMO_TIMEOUT_MS);
  try {
    const response = await fetch(`${API_BASE}/demo/session`, {
      method: "POST",
      cache: "no-store",
      credentials: "same-origin",
      signal: controller.signal,
    });
    if (!response.ok) {
      throw new Error(`demo session responded ${response.status}`);
    }
    const body: unknown = await response.json();
    const role = (body as { role?: unknown } | null)?.role;
    if (role !== "member") {
      throw new Error("demo session response has no role");
    }
  } finally {
    clearTimeout(timeoutTimer);
  }
}

// The static export keeps client state across router.refresh(). Mount a fresh
// document so Jobs reads the new account even when entry started on Jobs.
export function openDemoPage(path: string): void {
  window.location.assign(path);
}
