"use client";

/**
 * MT-874 — SSE-driven hook that keeps the notifications inbox query
 * in sync with the live ``/notifications/stream`` feed.
 *
 * Strategy: when a frame arrives, invalidate the React Query cache key
 * ``["notifications", "inbox"]`` so the panel re-fetches once. The
 * shared ``subscribeSse`` helper handles backoff + Last-Event-Id
 * resume. We do not append the frame directly to the query cache —
 * a single re-fetch keeps server-side ordering canonical even if the
 * SSE stream missed a frame during a Cloudflare cycle.
 */

import { useEffect } from "react";

import { useQueryClient } from "@tanstack/react-query";

import { subscribeSse } from "@/lib/sse-client";

import type { NotificationStreamFrame } from "./api-notifications";

export function useNotificationsStream(): void {
  const qc = useQueryClient();

  useEffect(() => {
    const sub = subscribeSse<NotificationStreamFrame>(
      "/notifications/stream",
      () => {
        qc.invalidateQueries({ queryKey: ["notifications"] });
      },
    );
    return sub.unsubscribe;
  }, [qc]);
}
