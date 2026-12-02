"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { ArrowRight, CheckCircle2, Server } from "lucide-react";

import { AppShell } from "@/components/app-shell";
import { buttonVariants } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { checkApiHealth } from "@/lib/api-client";

export default function StatusPage() {
  const [apiState, setApiState] = useState<{
    reachable: boolean;
    detail: string;
  }>({
    reachable: false,
    detail: "Checking backend API connection...",
  });

  useEffect(() => {
    let active = true;
    checkApiHealth().then((res) => {
      if (active) setApiState(res);
    });
    return () => {
      active = false;
    };
  }, []);

  return (
    <AppShell
      title="Hireex is running"
      description="Your self-hosted web interface is up. Follow the steps below to get started."
      primaryAction={
        <Link href="/welcome" className={buttonVariants({ size: "sm" })}>
          Start setup
          <ArrowRight className="ml-1.5 h-4 w-4" aria-hidden={true} />
        </Link>
      }
    >
      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <CheckCircle2 className="h-5 w-5 text-primary" aria-hidden={true} />
              Web interface ready
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-sm text-muted-foreground">
            <p>
              Hireex is installed and serving locally. No external accounts or
              default API keys are active until you choose them.
            </p>
            <div className="flex items-start gap-2 rounded-md border border-border bg-muted p-3">
              <Server className="mt-0.5 h-4 w-4 shrink-0 text-primary" aria-hidden={true} />
              <div>
                <p className="font-medium text-foreground">
                  Backend API: {apiState.reachable ? "Connected" : "Waiting"}
                </p>
                <p className="text-xs text-muted-foreground">
                  {apiState.detail}
                </p>
              </div>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="text-base">What to do next</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-sm">
            <ol className="list-decimal space-y-2 pl-5 text-foreground">
              <li>
                Open{" "}
                <Link
                  href="/welcome"
                  className="underline underline-offset-4 hover:text-primary"
                >
                  Setup
                </Link>{" "}
                to upload or paste your CV (or skip to explore sample postings).
              </li>
              <li>
                Turn on the public job boards you want in{" "}
                <Link
                  href="/sources"
                  className="underline underline-offset-4 hover:text-primary"
                >
                  Sources &amp; AI
                </Link>
                .
              </li>
              <li>
                Optionally connect a local model (Ollama) or your own API key
                for fit explanations, then check{" "}
                <Link
                  href="/operator"
                  className="underline underline-offset-4 hover:text-primary"
                >
                  Operator
                </Link>{" "}
                to verify background discovery health.
              </li>
            </ol>
          </CardContent>
        </Card>
      </div>
    </AppShell>
  );
}
