"use client";

/**
 * MT-51 — NerdPackGate.
 *
 * Wraps a top-level engineering route (Ingest / Score / Stats / Agent)
 * and renders a clean upsell screen when the caller lacks the
 * `nerd_pack` entitlement. Admins implicitly bypass via
 * `useEntitlement`. Sidebar nav already hides these routes from regular
 * users (see `app-sidebar.tsx`); this gate is the URL-bar-bypass guard.
 *
 * Behaviour:
 *   • Entitled (admin or paid Nerd Pack): renders children unchanged.
 *   • Not entitled: renders a centred upsell card with a CTA that
 *     drops the user on the public /pricing page where the Nerd Pack
 *     add-on row lives next to the Plus / Pro tiers.
 *
 * MT-325 + MT-338: the previous CTA pointed at `/billing?addon=nerd-pack`
 * which 404'd in every locale (no /billing route exists). The fix
 * re-targets to `/pricing?addon=nerd-pack` — that surface auto-scrolls
 * the Nerd Pack row into view and triggers checkout when the visitor is
 * a paid (Plus / Pro) user. Free visitors land on /pricing and can
 * upgrade to Plus or Pro alongside the addon (Nerd Pack is paid-only —
 * see `billing-actions.tsx` `plan !== "free"` gate).
 *
 * Render order: hooks are called unconditionally before the early
 * return so callers don't trip the React rules-of-hooks lint.
 */

import Link from "next/link";

import { useEntitlement } from "@/lib/entitlements";

interface NerdPackGateProps {
  children: React.ReactNode;
  /** Friendly name of the engineering surface, used in the upsell copy. */
  surface: string;
}

export function NerdPackGate({ children, surface }: NerdPackGateProps) {
  const entitled = useEntitlement("nerd_pack");
  if (entitled) return <>{children}</>;

  return (
    <main className="mx-auto flex max-w-xl flex-col items-start gap-6 px-4 py-16 sm:px-6">
      <div className="space-y-2">
        <p className="font-mono text-xs uppercase tracking-[0.18em] text-muted-foreground">
          Nerd Pack
        </p>
        <h1 className="font-display text-3xl leading-tight tracking-tight text-foreground sm:text-4xl">
          Want to peek under the hood?
        </h1>
      </div>
      <p className="max-w-prose text-base text-foreground/80">
        The {surface} surface shows the live pipeline behind your daily
        shortlist — ingest queues, scoring axes, agent runs. Read-only.
        Nothing to break. Useful if you like to see what's happening,
        skippable if you don't.
      </p>
      <div className="flex flex-wrap items-center gap-3">
        <Link
          href="/pricing?addon=nerd-pack"
          className="inline-flex items-center justify-center rounded-md bg-[color:var(--tier-next)] px-5 py-2.5 text-sm font-medium text-[color:var(--tier-next-foreground,white)] transition hover:opacity-90"
        >
          Add Nerd Pack — $1.99/mo
        </Link>
        <Link
          href="/"
          className="text-sm text-muted-foreground underline-offset-4 hover:underline"
        >
          Back to today&rsquo;s roles
        </Link>
      </div>
      {/* MT-325 + MT-329: secondary path for visitors who want the full
          plan matrix before deciding. Mirrors the "Compare all plans"
          link on /account so the affordance is consistent. */}
      <Link
        href="/pricing"
        className="text-sm text-muted-foreground underline-offset-4 hover:underline"
      >
        Or see all plans &rarr;
      </Link>
      <p className="text-xs text-muted-foreground">
        15% off when bundled with Plus or Pro at checkout.
      </p>
    </main>
  );
}
