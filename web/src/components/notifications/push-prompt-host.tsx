"use client";

/**
 * MT-349 — PWA push permission prompt UI.
 *
 * Renders nothing visually until the install + cool-off gate fires
 * (see `use-pwa-push-prompt.ts`). At that point we surface a single,
 * non-intrusive sonner toast with brand-on copy:
 *
 *   "Want a ping when fresh roles match what you set up?"
 *   "We'll only ping for roles that match. No spam, no sales."
 *   [Get fresh-role pings]   [Not now]
 *
 * Tap "Get fresh-role pings" → fires `Notification.requestPermission()`
 * once, records the user's decision, and (on grant) reports a `track`
 * event so we can measure opt-in rate without standing up a server-
 * side telemetry round-trip first.
 *
 * Rules of engagement:
 *   - Renders inside the `(main)` layout so we never toast on
 *     marketing / login surfaces.
 *   - Mounts the hook once per session — the hook itself dedupes via
 *     localStorage so re-renders / navigation don't re-prompt.
 *   - Reduced-motion safe: sonner respects `prefers-reduced-motion` and
 *     we don't add any custom animation.
 */

import { useTranslations } from "next-intl";
import { useCallback, useRef } from "react";
import { toast } from "sonner";

import { track } from "@/lib/analytics";
import {
  recordPromptDismissed,
  recordPromptResult,
  usePwaPushPrompt,
} from "@/hooks/use-pwa-push-prompt";

export function PushPromptHost(): null {
  const t = useTranslations("app.push_prompt");
  // Guard against React Strict-Mode double-mounts surfacing two toasts
  // back-to-back; the hook itself dedupes across sessions but a fast
  // double-fire inside a single session is still possible.
  const fired = useRef(false);

  const handleAccept = useCallback(async () => {
    if (typeof Notification === "undefined") {
      // No notification surface → nothing to do; treat as dismissed
      // so the user isn't pestered next session.
      recordPromptDismissed();
      return;
    }
    try {
      const result = await Notification.requestPermission();
      recordPromptResult(result);
      if (result === "granted") {
        track({
          name: "push_permission",
          props: { source: "post_install_toast", outcome: "granted" },
        });
        toast.success(t("granted_toast"));
      } else if (result === "denied") {
        track({
          name: "push_permission",
          props: { source: "post_install_toast", outcome: "denied" },
        });
      } else {
        track({
          name: "push_permission",
          props: { source: "post_install_toast", outcome: "default" },
        });
      }
    } catch {
      recordPromptDismissed();
    }
  }, [t]);

  const handleDismiss = useCallback(() => {
    recordPromptDismissed();
    track({
      name: "push_permission",
      props: { source: "post_install_toast", outcome: "dismissed" },
    });
  }, []);

  usePwaPushPrompt({
    onReadyToPrompt: () => {
      if (fired.current) return;
      fired.current = true;
      // Sonner's custom toast lets us own both buttons + the copy.
      toast(t("title"), {
        description: t("description"),
        duration: 12_000,
        action: {
          label: t("cta_accept"),
          onClick: handleAccept,
        },
        cancel: {
          label: t("cta_dismiss"),
          onClick: handleDismiss,
        },
      });
      track({
        name: "push_permission",
        props: { source: "post_install_toast", outcome: "shown" },
      });
    },
  });

  return null;
}
