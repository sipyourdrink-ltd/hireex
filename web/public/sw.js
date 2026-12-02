/**
 * MT-349 — minimal HireEx service worker.
 *
 * Scope: /
 *
 * Today: handles `push` + `notificationclick` so the browser can deliver
 * a fresh-roles ping once the user has granted permission. Daily fan-out
 * lives server-side (gated on MT-349 backend work — out of scope for
 * this round); shipping the SW now means the moment we POST a payload,
 * the lock-screen surface is already wired.
 *
 * Tomorrow: cache-first shells / offline triage are intentionally NOT
 * implemented here — the daily-shortlist UX is online-first and we
 * don't want a stale-cache footgun. Add a separate cache strategy file
 * if/when offline becomes scope.
 */

/* eslint-disable no-restricted-globals */
self.addEventListener("install", (event) => {
  // Take over as soon as we ship a new sw.js — no "stale SW for one
  // session" tail. waitUntil keeps the lifecycle promise honest.
  event.waitUntil(self.skipWaiting());
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("push", (event) => {
  // Server payload shape (when MT-349 backend lands):
  //   { title: string, body: string, url?: string, tag?: string }
  // Falls back to a brand-on default when the platform fires a
  // contentless push (some browsers do this on subscription-restore).
  const fallback = {
    title: "HireEx",
    body: "Fresh roles match what you set up.",
    url: "/",
    tag: "hx-fresh-roles",
  };
  let payload = fallback;
  try {
    if (event.data) {
      const parsed = event.data.json();
      payload = { ...fallback, ...parsed };
    }
  } catch (_err) {
    // Treat non-JSON pushes as the contentless case — keep the fallback.
  }

  const notificationOpts = {
    body: payload.body,
    icon: "/brand/icons/icon-192.png",
    badge: "/brand/icons/icon-192.png",
    tag: payload.tag || "hx-fresh-roles",
    data: { url: payload.url || "/" },
    // Safari + Chrome: rely on the browser's renotify default; we do not
    // request `requireInteraction` so the OS dismiss UX stays native.
  };

  event.waitUntil(self.registration.showNotification(payload.title, notificationOpts));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = (event.notification.data && event.notification.data.url) || "/";

  event.waitUntil(
    self.clients
      .matchAll({ type: "window", includeUncontrolled: true })
      .then((clients) => {
        // Focus an existing tab if we have one, otherwise open a new
        // window. The same-origin check keeps things safe even if the
        // payload URL was tampered with.
        for (const client of clients) {
          try {
            const url = new URL(client.url);
            if (url.origin === self.location.origin) {
              client.focus();
              if ("navigate" in client && target !== client.url) {
                return client.navigate(target);
              }
              return undefined;
            }
          } catch (_err) {
            // ignore malformed client URL
          }
        }
        return self.clients.openWindow(target);
      }),
  );
});
