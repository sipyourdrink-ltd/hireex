/* MT-979 — per-user admin detail root.
 *
 * Pipeline lives at `[id]/pipeline`; this surface mounts operator-action
 * cards (Nerd Pack grant). Future panels can be appended without
 * touching the pipeline subroute.
 *
 * The "Send login link" card (MT-970) came off on 2026-08-15 when
 * HireEx closed: it was an email input that drove a GoTrue instance
 * that no longer exists.
 */
"use client";

import { use } from "react";

import { NerdPackCard } from "./_components/nerd-pack-card";

import { useAdminUsers } from "@/lib/admin";

export default function AdminUserDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  // Reuse the list query to resolve target email; deep-links still
  // get the form default once the cached list lands.
  const { data } = useAdminUsers({ limit: 200, offset: 0 });
  const target = data?.users.find((u) => u.id === id);

  return (
    <section className="space-y-4">
      <header className="flex items-baseline justify-between">
        <h2 className="text-lg font-medium">{target?.email ?? id}</h2>
      </header>
      <NerdPackCard
        userId={id}
        hasNerdPack={target?.has_nerd_pack ?? false}
        nerdPackUntil={target?.nerd_pack_until ?? null}
      />
    </section>
  );
}
