"use client";

import { useEffect, useState } from "react";
import { getDemoStatus } from "@/lib/demo-client";

export function isHostedDemo() {
  return typeof window !== "undefined" && window.location.hostname === "demo.hireex.ai";
}

// The same static export serves all deployments. A signed-in demo visitor
// and an ordinary workspace member have the same account role.
export function useDemoMode() {
  const [mode, setMode] = useState<"checking" | "demo" | "regular" | "unknown">("checking");
  useEffect(() => {
    const controller = new AbortController();
    const probe = isHostedDemo() ? Promise.resolve(true)
      : getDemoStatus(controller.signal);
    void probe.then((demo) => {
      if (!controller.signal.aborted) setMode(demo === true ? "demo" : demo === false ? "regular" : "unknown");
    }).catch(() => {
      if (!controller.signal.aborted) setMode("unknown");
    });
    return () => controller.abort();
  }, []);
  return mode;
}
