"use client";

import React, { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { CheckCircle2 } from "lucide-react";

import { AppShell } from "@/components/app-shell";
import { buttonVariants } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { stopEmailByToken } from "@/lib/api-client";

function StoppedContent() {
  const params = useSearchParams();
  const token = params.get("token");
  const [message, setMessage] = useState<string>(
    token
      ? "Turning off email summaries..."
      : "Email summaries can be turned off at any time in Notifications settings.",
  );

  useEffect(() => {
    if (!token) return;
    let active = true;
    stopEmailByToken(token).then((res) => {
      if (active) setMessage(res.message);
    });
    return () => {
      active = false;
    };
  }, [token]);

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <CheckCircle2 className="h-5 w-5 text-primary" aria-hidden={true} />
          Email summary preference updated
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-4 text-sm text-muted-foreground">
        <p className="text-foreground">{message}</p>
        <Link
          href="/notifications"
          className={buttonVariants({ variant: "outline", size: "sm" })}
        >
          Open notification settings
        </Link>
      </CardContent>
    </Card>
  );
}

export default function NotificationsStoppedPage() {
  return (
    <AppShell
      title="Email summaries stopped"
      description="No sign-in is required to stop email updates."
    >
      <Suspense
        fallback={
          <p className="text-sm text-muted-foreground">
            Updating your preference...
          </p>
        }
      >
        <StoppedContent />
      </Suspense>
    </AppShell>
  );
}
