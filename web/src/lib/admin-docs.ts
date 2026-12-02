/* MT-48 — TanStack Query hooks for the /admin/docs API.
 *
 * Both hooks hit the existing admin proxy at /api/admin/docs/*
 * (the catch-all route.ts already forwards any path under /api/admin).
 * No new Next proxy route needed. */
"use client";

import { useQuery } from "@tanstack/react-query";

const PROXY_PREFIX = "/api/admin";

async function jget<T>(path: string): Promise<T> {
  const res = await fetch(`${PROXY_PREFIX}${path}`, {
    cache: "no-store",
    credentials: "include",
  });
  if (!res.ok) {
    throw new Error(`admin GET ${path}: ${res.status}`);
  }
  return (await res.json()) as T;
}

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export type DocItem = {
  slug: string;
  title: string;
  has_ru: boolean;
  group: string;
};

export type DocGroup = {
  group: string;
  items: DocItem[];
};

export type DocDetail = {
  slug: string;
  title: string;
  content_md: string;
  content_md_ru: string | null;
  last_updated: string | null;
};

// ---------------------------------------------------------------------------
// Hooks
// ---------------------------------------------------------------------------

export function useAdminDocsList() {
  return useQuery<DocGroup[]>({
    queryKey: ["admin", "docs", "list"],
    queryFn: () => jget<DocGroup[]>("/docs"),
    staleTime: 60_000,
  });
}

export function useAdminDoc(slug: string) {
  return useQuery<DocDetail>({
    queryKey: ["admin", "docs", "doc", slug],
    queryFn: () => jget<DocDetail>(`/docs/${slug}`),
    staleTime: 60_000,
    enabled: Boolean(slug),
  });
}
