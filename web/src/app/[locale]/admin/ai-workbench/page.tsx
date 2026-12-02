/* MT-870 — admin AI workbench route.
 *
 * Mounted at ``/admin/ai-workbench``. The admin shell layout already
 * 404s for non-admins via ``useEntitlement("admin")`` + the middleware
 * redirect, so this page assumes the user passed both gates by the
 * time it renders. The component itself owns the chat lifecycle.
 *
 * Defence-in-depth: the same ``useEntitlement("admin")`` check fires
 * here too — a future refactor that lifts a child route out of the
 * admin shell layout (without porting the gate) would otherwise leak
 * the workbench surface; the redundant check keeps that footgun out
 * of reach.
 */
"use client";

import { notFound } from "next/navigation";

import { AiChatWorkbench } from "@/components/ai/ai-chat-workbench";
import { useCurrentUser } from "@/lib/auth";
import { useEntitlement } from "@/lib/entitlements";

export default function AdminAiWorkbenchPage(): React.ReactElement {
  const { isLoading } = useCurrentUser();
  const isAdmin = useEntitlement("admin");
  if (isLoading) {
    return <div className="h-[480px]" aria-hidden />;
  }
  if (!isAdmin) notFound();
  return <AiChatWorkbench />;
}
