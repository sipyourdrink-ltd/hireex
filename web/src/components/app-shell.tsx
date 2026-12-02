"use client";

import React from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  Bell,
  Briefcase,
  CheckCircle2,
  Compass,
  Database,
  Eye,
  EyeOff,
  FolderKanban,
  Moon,
  Radio,
  Rows3,
  Rows4,
  ShieldCheck,
  Sun,
  Undo2,
  UserRound,
  X,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { useWorkspace } from "@/lib/workspace-context";

interface NavItem {
  href: string;
  label: string;
  icon: React.ComponentType<{ className?: string; "aria-hidden"?: boolean }>;
}

const JOB_SEEKER_NAV: NavItem[] = [
  { href: "/", label: "Postings", icon: Briefcase },
  { href: "/applications", label: "Applications", icon: FolderKanban },
  { href: "/discovery", label: "Discovery", icon: Activity },
  { href: "/notifications", label: "Notifications", icon: Bell },
  { href: "/sources", label: "Sources & AI", icon: Radio },
  { href: "/profile", label: "Profile", icon: UserRound },
  { href: "/data", label: "Data & Privacy", icon: Database },
  { href: "/welcome", label: "Setup", icon: Compass },
];

const OPERATOR_NAV: NavItem[] = [
  { href: "/status", label: "Install Check", icon: CheckCircle2 },
  { href: "/operator", label: "Operator", icon: ShieldCheck },
];

export interface AppShellProps {
  title: string;
  description: string;
  primaryAction?: React.ReactNode;
  isSample?: boolean;
  missingHint?: string;
  children: React.ReactNode;
}

export function AppShell({
  title,
  description,
  primaryAction,
  isSample = false,
  missingHint,
  children,
}: AppShellProps) {
  const pathname = usePathname();
  const {
    theme,
    toggleTheme,
    density,
    setDensity,
    hideScores,
    setHideScores,
    undoBanner,
    dismissUndo,
    aiConfigured,
  } = useWorkspace();

  return (
    <div className="min-h-screen bg-background text-foreground">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-50 focus:rounded-md focus:bg-primary focus:px-4 focus:py-2 focus:text-primary-foreground"
      >
        Skip to main content
      </a>

      <div className="mx-auto flex min-h-screen max-w-7xl flex-col md:flex-row">
        <aside
          aria-label="Primary navigation"
          className="w-full border-b border-border bg-card md:w-60 md:shrink-0 md:border-r md:border-b-0"
        >
          <div className="flex items-center justify-between px-4 py-4 md:block">
            <Link
              href="/"
              className="inline-flex items-center gap-2 text-base font-semibold tracking-tight text-foreground"
            >
              <Compass className="h-5 w-5 text-primary" aria-hidden={true} />
              <span>Hireex</span>
            </Link>
            <p className="mt-1 hidden text-xs text-muted-foreground md:block">
              Self-hosted job search
            </p>
          </div>

          <nav className="flex gap-1 overflow-x-auto px-2 pb-3 md:flex-col md:gap-0.5 md:px-3 md:pb-6">
            {JOB_SEEKER_NAV.map((item) => {
              const Icon = item.icon;
              const active =
                item.href === "/"
                  ? pathname === "/"
                  : pathname.startsWith(item.href);
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  aria-current={active ? "page" : undefined}
                  className={`flex shrink-0 items-center gap-2.5 rounded-md px-3 py-2 text-sm font-medium ${
                    active
                      ? "bg-accent text-accent-foreground"
                      : "text-muted-foreground hover:bg-muted hover:text-foreground"
                  }`}
                >
                  <Icon className="h-4 w-4 shrink-0" aria-hidden={true} />
                  <span>{item.label}</span>
                </Link>
              );
            })}

            <div className="my-2 hidden border-t border-border md:block" />

            {OPERATOR_NAV.map((item) => {
              const Icon = item.icon;
              const active = pathname.startsWith(item.href);
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  aria-current={active ? "page" : undefined}
                  className={`flex shrink-0 items-center gap-2.5 rounded-md px-3 py-2 text-sm font-medium ${
                    active
                      ? "bg-accent text-accent-foreground"
                      : "text-muted-foreground hover:bg-muted hover:text-foreground"
                  }`}
                >
                  <Icon className="h-4 w-4 shrink-0" aria-hidden={true} />
                  <span>{item.label}</span>
                </Link>
              );
            })}
          </nav>
        </aside>

        <div className="flex min-w-0 flex-1 flex-col">
          <header className="border-b border-border bg-card px-4 py-4 sm:px-8">
            <div className="flex flex-wrap items-start justify-between gap-4">
              <div className="min-w-0">
                <h1 className="text-xl font-semibold tracking-tight text-foreground">
                  {title}
                </h1>
                <p className="mt-1 text-sm text-muted-foreground">
                  {description}
                </p>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => setHideScores(!hideScores)}
                  aria-pressed={hideScores}
                  aria-label={
                    hideScores ? "Show fit scores" : "Hide fit scores"
                  }
                >
                  {hideScores ? (
                    <Eye className="mr-1.5 h-4 w-4" aria-hidden={true} />
                  ) : (
                    <EyeOff className="mr-1.5 h-4 w-4" aria-hidden={true} />
                  )}
                  <span>{hideScores ? "Show fit" : "Hide fit"}</span>
                </Button>

                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() =>
                    setDensity(
                      density === "comfortable" ? "compact" : "comfortable",
                    )
                  }
                  aria-label={
                    density === "comfortable"
                      ? "Comfortable — switch density"
                      : "Compact — switch density"
                  }
                >
                  {density === "comfortable" ? (
                    <Rows3 className="mr-1.5 h-4 w-4" aria-hidden={true} />
                  ) : (
                    <Rows4 className="mr-1.5 h-4 w-4" aria-hidden={true} />
                  )}
                  <span>
                    {density === "comfortable" ? "Comfortable" : "Compact"}
                  </span>
                </Button>

                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={toggleTheme}
                  aria-label={
                    theme === "dark"
                      ? "Light — switch to light theme"
                      : "Dark — switch to dark theme"
                  }
                >
                  {theme === "dark" ? (
                    <Sun className="mr-1.5 h-4 w-4" aria-hidden={true} />
                  ) : (
                    <Moon className="mr-1.5 h-4 w-4" aria-hidden={true} />
                  )}
                  <span>{theme === "dark" ? "Light" : "Dark"}</span>
                </Button>

                {primaryAction}
              </div>
            </div>
          </header>

          <main
            id="main-content"
            tabIndex={-1}
            className="flex-1 space-y-6 px-4 py-6 sm:px-8"
          >
            {(isSample || !aiConfigured || missingHint) && (
              <section
                aria-label="Workspace status notice"
                className="rounded-lg border border-border bg-muted px-4 py-3 text-sm text-foreground"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="space-y-1">
                    {isSample && (
                      <p>
                        <strong className="font-semibold">Sample data:</strong>{" "}
                        You are viewing clearly marked example entries with
                        invented companies. Connect your sources in{" "}
                        <Link
                          href="/sources"
                          className="underline underline-offset-4 hover:text-primary"
                        >
                          Sources &amp; AI
                        </Link>{" "}
                        or finish{" "}
                        <Link
                          href="/welcome"
                          className="underline underline-offset-4 hover:text-primary"
                        >
                          Setup
                        </Link>{" "}
                        to load your own postings.
                      </p>
                    )}
                    {!aiConfigured && (
                      <p className="text-muted-foreground">
                        AI is not configured yet. Postings remain readable
                        without AI; add a local model or your own API key in{" "}
                        <Link
                          href="/sources"
                          className="text-foreground underline underline-offset-4 hover:text-primary"
                        >
                          Sources &amp; AI
                        </Link>{" "}
                        when you want automatic fit explanations.
                      </p>
                    )}
                    {missingHint && (
                      <p className="text-muted-foreground">{missingHint}</p>
                    )}
                  </div>
                </div>
              </section>
            )}

            {undoBanner && (
              <div
                role="status"
                aria-live="polite"
                className="flex items-center justify-between gap-4 rounded-lg border border-border bg-card px-4 py-3 text-sm shadow-sm"
              >
                <span>{undoBanner.message}</span>
                <div className="flex items-center gap-2">
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      undoBanner.onUndo();
                      dismissUndo();
                    }}
                  >
                    <Undo2 className="mr-1.5 h-4 w-4" aria-hidden={true} />
                    Undo
                  </Button>
                  <Button
                    type="button"
                    size="icon"
                    variant="ghost"
                    onClick={dismissUndo}
                    aria-label="Dismiss notification"
                  >
                    <X className="h-4 w-4" aria-hidden={true} />
                  </Button>
                </div>
              </div>
            )}

            {children}
          </main>
        </div>
      </div>
    </div>
  );
}
