/**
 * MT-874 — typed client for the in-app notifications API.
 *
 * Mirrors the FastAPI surface in ``api/routes/notifications.py``:
 *
 *   GET    /notifications                 → list inbox (open rows only)
 *   GET    /notifications/stream          → SSE tail (subscribed via the
 *                                           shared ``sse-client`` helper)
 *   POST   /notifications/{id}/dismiss    → soft-delete
 *
 * The fetch wrapper inherits the same posture as ``web/src/lib/api.ts``:
 * cookie-bearing (``credentials: include``) so the ``hireex-session``
 * cookie reaches ``api.example.com`` across the same-site subdomain split.
 *
 * MVP only — no batch dismiss, no read-vs-dismiss split, no severity
 * filter. Future hooks (``mark-read``, kind filter, preferences) plug
 * into this module without breaking the panel.
 */

import { API_BASE } from "@/lib/api";

export type NotificationKind =
  | "score_drain_complete"
  | "wallet_low"
  | "paid_call_succeeded"
  | (string & {});

export interface Notification {
  id: string;
  kind: NotificationKind;
  title: string;
  body: string | null;
  created_at: string;
  read_at: string | null;
}

export interface NotificationListResponse {
  rows: Notification[];
  next_cursor: string | null;
}

/** SSE frame shape — matches ``_sse_event_generator`` in the route. */
export interface NotificationStreamFrame {
  id: string;
  kind: string;
  title: string;
  body: string | null;
  created_at: string;
}

async function jsonOrThrow<T>(res: Response): Promise<T> {
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new Error(`notifications API ${res.status}: ${text || res.statusText}`);
  }
  if (res.status === 204) return undefined as unknown as T;
  return (await res.json()) as T;
}

export async function fetchNotifications(
  before_id?: string | null,
  limit = 50,
): Promise<NotificationListResponse> {
  const url = new URL(`${API_BASE}/notifications`);
  url.searchParams.set("limit", String(limit));
  if (before_id) url.searchParams.set("before_id", before_id);
  const res = await fetch(url.toString(), {
    cache: "no-store",
    credentials: "include",
  });
  return jsonOrThrow<NotificationListResponse>(res);
}

export async function dismissNotification(id: string): Promise<void> {
  const res = await fetch(`${API_BASE}/notifications/${id}/dismiss`, {
    method: "POST",
    credentials: "include",
  });
  await jsonOrThrow<void>(res);
}
