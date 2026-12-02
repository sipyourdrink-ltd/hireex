"use client";

import { Suspense } from "react";

import { NerdPackGate } from "@/components/upsell/nerd-pack-gate";
import { SettingsClient } from "./_components/settings-client";

// SettingsTabs calls `useSearchParams` to persist the active tab in the
// URL. Next.js 16's static-export bailout requires a Suspense boundary
// around any `useSearchParams` consumer — without it, `pnpm build` fails
// with "missing-suspense-with-csr-bailout" on this route.
//
// MT-51: this page is the engineering-config surface (backend, sources,
// scoring, advanced). Gated behind Nerd Pack so regular users land on
// the clean /account page for plan/email/sign-out instead.
export default function SettingsPage() {
  return (
    <NerdPackGate surface="Settings">
      <Suspense fallback={null}>
        <SettingsClient />
      </Suspense>
    </NerdPackGate>
  );
}
