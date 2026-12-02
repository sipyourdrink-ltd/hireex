/* User pill in the main layout's top bar (MT-05 step 9).
 *
 * Renders an avatar (initials from email), the email truncated to ~20
 * chars, and a caret. Clicking opens a dropdown with `Account` →
 * `/account` and `Sign out` → POSTs `/auth/logout` via `useSignOut`.
 *
 * Loading state: pulse-skeleton pill. Unauth state: render nothing —
 * the middleware should have redirected before this layout mounted,
 * but we belt-and-brace the hidden-rerender path. */
"use client";

import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import { ChevronDown, LogOut, Shield, User } from "lucide-react";
import { useTranslations } from "next-intl";
import Link from "next/link";

import { cn } from "@/lib/utils";
import { useCurrentUser, useSignOut } from "@/lib/auth";

const ITEM_CLS = cn(
  "flex cursor-pointer items-center gap-2 rounded px-2 py-1.5 text-sm",
  "text-muted-foreground outline-none",
  "hover:bg-accent hover:text-foreground",
  "focus:bg-accent focus:text-foreground",
);

function initialsOf(email: string): string {
  const local = email.split("@", 1)[0] ?? email;
  const parts = local.split(/[._-]+/).filter(Boolean);
  const head = (parts[0] ?? local).slice(0, 1);
  const tail = (parts[1] ?? "").slice(0, 1);
  return (head + tail || head || "?").toUpperCase();
}

function truncate(s: string, n: number): string {
  return s.length > n ? `${s.slice(0, n - 1)}…` : s;
}

export function UserMenu() {
  const t = useTranslations("app.user_menu");
  const { user, isLoading } = useCurrentUser();
  const signOut = useSignOut();

  if (isLoading) {
    return (
      <div
        aria-hidden
        // MT-341: 44px on mobile (Apple HIG), 32px from sm+ to keep desktop
        // density. Same pill-shape so layout doesn't shift when the
        // skeleton swaps to the live menu trigger.
        className="flex h-11 sm:h-8 items-center gap-2 rounded-full border border-border bg-muted/40 px-2"
      >
        <span className="size-6 animate-pulse rounded-full bg-muted" />
        <span className="hidden h-3 w-24 animate-pulse rounded bg-muted sm:block" />
      </div>
    );
  }

  if (!user) return null;

  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger asChild>
        <button
          type="button"
          aria-label={t("open_label")}
          className={cn(
            // MT-341: 44px on mobile, 32px from sm+ — same rationale as the
            // loading shell above; keeps the avatar pill thumb-friendly on
            // phones without bloating desktop chrome.
            "flex h-11 sm:h-8 items-center gap-2 rounded-full border border-border bg-background px-2 text-sm",
            "hover:bg-accent hover:text-foreground",
            "data-[state=open]:bg-accent data-[state=open]:text-foreground",
          )}
        >
          <span
            aria-hidden
            className="flex size-6 items-center justify-center rounded-full bg-primary/10 text-[11px] font-semibold uppercase text-primary"
          >
            {initialsOf(user.email)}
          </span>
          <span className="hidden max-w-[20ch] truncate text-muted-foreground sm:inline">
            {truncate(user.email, 20)}
          </span>
          <ChevronDown
            aria-hidden
            className="size-3.5 text-muted-foreground"
          />
        </button>
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content
          align="end"
          sideOffset={6}
          className={cn(
            "z-50 min-w-[12rem] rounded-md border border-border bg-popover p-1 text-popover-foreground shadow-md outline-none",
            "data-[state=open]:animate-in data-[state=closed]:animate-out",
            "data-[state=open]:fade-in-0 data-[state=closed]:fade-out-0",
          )}
        >
          <div className="px-2 py-1.5 text-xs text-muted-foreground">
            {user.email}
          </div>
          <DropdownMenu.Separator className="my-1 h-px bg-border" />
          <DropdownMenu.Item asChild className={ITEM_CLS}>
            <Link
              href="/account"
              data-umami-event="click-account"
              data-umami-event-source="user-menu"
            >
              <User className="size-4" />
              <span>{t("account_link")}</span>
            </Link>
          </DropdownMenu.Item>
          {user.is_admin ? (
            <DropdownMenu.Item asChild className={ITEM_CLS}>
              <Link
                href="/admin/dashboard"
                data-umami-event="click-admin"
                data-umami-event-source="user-menu"
              >
                <Shield className="size-4" />
                <span>Admin</span>
              </Link>
            </DropdownMenu.Item>
          ) : null}
          {/* MT-330: localStorage-backed Advanced toggle removed — any
              signed-in user could flip it and reach engineering surfaces.
              ``/advanced/*`` is now gated by useEntitlement("admin") in
              the AdvancedLayout; admins navigate via the Admin link
              above, regular and Nerd Pack users have no path. */}
          <DropdownMenu.Separator className="my-1 h-px bg-border" />
          <DropdownMenu.Item
            onSelect={(event) => {
              event.preventDefault();
              // Umami goal — fire on click before the network call so a
              // long signOut() does not lose the event when the route
              // unmounts. Guard for SSR / blocked tracker.
              if (
                typeof window !== "undefined" &&
                (window as unknown as { umami?: { track: (n: string) => void } }).umami
              ) {
                (window as unknown as { umami: { track: (n: string) => void } }).umami.track(
                  "click-signout",
                );
              }
              void signOut();
            }}
            className={ITEM_CLS}
          >
            <LogOut className="size-4" />
            <span>{t("sign_out")}</span>
          </DropdownMenu.Item>
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}
