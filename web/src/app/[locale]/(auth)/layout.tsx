/* Bare shell for the (auth) route group: no sidebar, no header. The
 * main `(main)` layout would otherwise wrap /login behind the user
 * menu, which is wrong for unauthenticated visitors.
 *
 * MT-347: `min-h-dvh` (dynamic viewport height) tracks the iOS Safari
 * keyboard so the centered card stays visible when the user taps the
 * email input. `min-h-screen` (= 100vh) measured the keyboardless
 * viewport, leaving the card pushed above the visible area on iPhones.
 * Old iOS gracefully falls back to vh — no regression. We also pin a
 * `min-h-[100svh]` floor so the card never sits below the small-vh
 * baseline on devices where dvh transiently shrinks below it. */
import type { ReactNode } from "react";

export default function AuthLayout({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-dvh min-h-[100svh] items-center justify-center bg-background p-6 pt-[env(safe-area-inset-top)] pb-[env(safe-area-inset-bottom)]">
      {children}
    </div>
  );
}
