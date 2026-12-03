"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { ArrowLeft, ArrowRight, CheckCircle2, Lock, Upload } from "lucide-react";

import { AppShell } from "@/components/app-shell";
import { LocalModelPanel } from "@/components/local-model-panel";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { fetchSources } from "@/lib/api-client";
import {
  acceptInviteToken,
  inspectInviteToken,
  type InviteTokenInfo,
} from "@/lib/operator-client";
import { SAMPLE_SOURCES } from "@/lib/sample-data";
import type { SourceDescriptor } from "@/lib/types";
import { useWorkspace } from "@/lib/workspace-context";

export default function WelcomePage() {
  const {
    enabledSources,
    setEnabledSources,
    followedCompanies,
    setFollowedCompanies,
    localModel,
    setLocalModel,
    aiKeyConfigured,
    setAiKeyConfigured,
  } = useWorkspace();

  const [sources, setSources] = useState<SourceDescriptor[]>(SAMPLE_SOURCES);
  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [cvText, setCvText] = useState("");
  const [cvFileName, setCvFileName] = useState<string | null>(null);
  const [companyDraft, setCompanyDraft] = useState("");
  const [apiKeyDraft, setApiKeyDraft] = useState("");
  const [skippedSteps, setSkippedSteps] = useState<number[]>([]);
  const [finished, setFinished] = useState(false);

  const [inviteToken, setInviteToken] = useState<string | null>(null);
  const [inviteInfo, setInviteInfo] = useState<InviteTokenInfo | null>(null);
  const [inviteError, setInviteError] = useState<string | null>(null);
  const [inviteBusy, setInviteBusy] = useState(false);
  const [inviteMessage, setInviteMessage] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    fetchSources().then((res) => {
      if (active) setSources(res.sources);
    });
    if (typeof window !== "undefined") {
      const params = new URLSearchParams(window.location.search);
      const tok = params.get("invite")?.trim() || null;
      if (tok) {
        inspectInviteToken(tok).then((res) => {
          if (!active) return;
          setInviteToken(tok);
          if (res.ok) {
            setInviteInfo(res.invite);
            setInviteError(null);
          } else {
            setInviteInfo(null);
            setInviteError(res.detail);
          }
        });
      }
    }
    return () => {
      active = false;
    };
  }, []);

  const handleAcceptInvite = async () => {
    if (!inviteToken) return;
    setInviteBusy(true);
    setInviteError(null);
    const res = await acceptInviteToken(inviteToken);
    setInviteBusy(false);
    if (res.ok) {
      setInviteInfo((prev) =>
        prev
          ? { ...prev, status: "accepted" }
          : { status: "accepted", email: res.result.email, expires_at: null },
      );
      setInviteMessage(res.result.message);
    } else {
      setInviteError(res.detail);
    }
  };

  const handleSkip = () => {
    setSkippedSteps((prev) => [...new Set([...prev, step])]);
    if (step < 3) {
      setStep((s) => (s + 1) as 1 | 2 | 3);
    } else {
      setFinished(true);
    }
  };

  const handleNext = () => {
    if (step === 3 && apiKeyDraft.trim()) {
      setAiKeyConfigured(true);
    }
    if (step < 3) {
      setStep((s) => (s + 1) as 1 | 2 | 3);
    } else {
      setFinished(true);
    }
  };

  const handleAddCompany = () => {
    const clean = companyDraft.trim();
    if (!clean) return;
    setFollowedCompanies([...new Set([...followedCompanies, clean])]);
    setCompanyDraft("");
  };

  return (
    <AppShell
      title="Welcome to Hireex"
      description="Three short steps to set up your self-hosted job search. Every step can be skipped."
      isSample={skippedSteps.length > 0 || !cvText.trim()}
      primaryAction={
        <Link
          href="/"
          className={buttonVariants({ variant: "outline", size: "sm" })}
        >
          Open postings
        </Link>
      }
    >
      {inviteToken && (
        <Card aria-label="Invitation">
          <CardHeader>
            <CardTitle className="text-lg">Server invitation</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-sm">
            {inviteError ? (
              <p role="alert" className="text-foreground">
                {inviteError}
              </p>
            ) : inviteInfo ? (
              inviteInfo.status === "accepted" ? (
                <p className="text-foreground">
                  {inviteMessage ??
                    `Invitation accepted for ${inviteInfo.email}. You can now sign in and complete setup below.`}
                </p>
              ) : (
                <div className="space-y-3">
                  <p className="text-muted-foreground">
                    You have been invited as{" "}
                    <span className="font-medium text-foreground">
                      {inviteInfo.email}
                    </span>
                    . Accept this invitation to enable sign-in for your account.
                  </p>
                  <Button
                    type="button"
                    disabled={inviteBusy}
                    onClick={handleAcceptInvite}
                  >
                    {inviteBusy
                      ? "Accepting invitation..."
                      : "Accept invitation and send sign-in link"}
                  </Button>
                </div>
              )
            ) : (
              <p className="text-muted-foreground">Checking invitation link...</p>
            )}
          </CardContent>
        </Card>
      )}

      {/* Visible step progress */}
      <nav aria-label="Setup progress" className="flex items-center gap-3 text-sm">
        {[
          { num: 1 as const, label: "1. Your CV" },
          { num: 2 as const, label: "2. Where to look" },
          { num: 3 as const, label: "3. AI model" },
        ].map((item) => (
          <button
            key={item.num}
            type="button"
            onClick={() => {
              setFinished(false);
              setStep(item.num);
            }}
            aria-current={!finished && step === item.num ? "step" : undefined}
            className={`rounded-md border px-3 py-1.5 font-medium ${
              !finished && step === item.num
                ? "border-primary bg-accent text-accent-foreground"
                : "border-border bg-card text-muted-foreground hover:text-foreground"
            }`}
          >
            {item.label}
          </button>
        ))}
      </nav>

      {finished ? (
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-lg">
              <CheckCircle2 className="h-5 w-5 text-primary" aria-hidden={true} />
              Setup complete
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-4 text-sm">
            <p className="text-muted-foreground">
              {skippedSteps.length > 0
                ? "You skipped one or more steps, so Hireex is showing clearly marked sample data until you add your own details."
                : "Your preferences are ready. You can review postings or start a discovery run now."}
            </p>
            <div className="flex flex-wrap gap-2">
              <Link href="/" className={buttonVariants()}>
                Go to postings
              </Link>
              <Link
                href="/discovery"
                className={buttonVariants({ variant: "outline" })}
              >
                Run discovery
              </Link>
            </div>
          </CardContent>
        </Card>
      ) : (
        <Card>
          <CardHeader>
            <CardTitle className="text-lg">
              {step === 1 && "Step 1 of 3: Share your CV (optional)"}
              {step === 2 && "Step 2 of 3: Choose where to look (optional)"}
              {step === 3 && "Step 3 of 3: Choose how to run AI (optional)"}
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-5">
            {step === 1 && (
              <div className="space-y-4">
                <p className="flex items-center gap-2 rounded-md bg-muted px-3 py-2 text-sm text-muted-foreground">
                  <Lock className="h-4 w-4 shrink-0 text-primary" aria-hidden={true} />
                  <span>
                    Privacy: Your CV stays on your own Hireex server. It is
                    never sent to any outside service unless you configure an AI
                    provider yourself.
                  </span>
                </p>

                <div className="space-y-1.5">
                  <Label htmlFor="cv-file-upload">Upload a CV file</Label>
                  <div className="flex items-center gap-3">
                    <Input
                      id="cv-file-upload"
                      type="file"
                      accept=".pdf,.docx,.txt,.md"
                      onChange={(e) => {
                        const file = e.target.files?.[0];
                        setCvFileName(file ? file.name : null);
                      }}
                    />
                    <Upload className="h-4 w-4 text-muted-foreground" aria-hidden={true} />
                  </div>
                  {cvFileName && (
                    <p className="text-xs text-muted-foreground">
                      Selected file: {cvFileName}
                    </p>
                  )}
                </div>

                <div className="space-y-1.5">
                  <Label htmlFor="cv-paste-text">Or paste CV text</Label>
                  <Textarea
                    id="cv-paste-text"
                    rows={6}
                    value={cvText}
                    onChange={(e) => setCvText(e.target.value)}
                    placeholder="Paste your experience, core skills, and target roles..."
                  />
                </div>
              </div>
            )}

            {step === 2 && (
              <div className="space-y-5">
                <p className="text-sm text-muted-foreground">
                  Pick the public job boards Hireex should check. Every source
                  links back to the original posting.
                </p>

                <div className="grid gap-3 sm:grid-cols-2">
                  {sources.map((src) => (
                    <div
                      key={src.name}
                      className="flex items-center justify-between rounded-md border border-border px-3 py-2.5"
                    >
                      <Label
                        htmlFor={`welcome-src-${src.name}`}
                        className="text-sm font-medium"
                      >
                        {src.label}
                      </Label>
                      <Switch
                        id={`welcome-src-${src.name}`}
                        checked={Boolean(enabledSources[src.name])}
                        onCheckedChange={(checked) =>
                          setEnabledSources({
                            ...enabledSources,
                            [src.name]: Boolean(checked),
                          })
                        }
                      />
                    </div>
                  ))}
                </div>

                <div className="space-y-2">
                  <Label htmlFor="welcome-company-input">
                    Companies to follow (optional)
                  </Label>
                  <div className="flex gap-2">
                    <Input
                      id="welcome-company-input"
                      value={companyDraft}
                      onChange={(e) => setCompanyDraft(e.target.value)}
                      placeholder="Add a company name"
                    />
                    <Button
                      type="button"
                      variant="outline"
                      onClick={handleAddCompany}
                    >
                      Add
                    </Button>
                  </div>
                  {followedCompanies.length > 0 && (
                    <p className="text-xs text-muted-foreground">
                      Following: {followedCompanies.join(", ")}
                    </p>
                  )}
                </div>
              </div>
            )}

            {step === 3 && (
              <div className="space-y-5">
                <p className="text-sm text-muted-foreground">
                  AI is optional. Without AI, Hireex still collects postings and
                  lets you search, filter, and track applications.
                </p>

                <LocalModelPanel value={localModel} onChange={setLocalModel} />

                <div className="space-y-3 rounded-lg border border-border p-4">
                  <h2 className="text-sm font-semibold text-foreground">
                    Or use your own provider key
                  </h2>
                  <p className="flex items-center gap-2 text-xs text-muted-foreground">
                    <Lock className="h-3.5 w-3.5 shrink-0 text-primary" aria-hidden={true} />
                    <span>
                      Hireex ships with no built-in key. If you enter your own
                      OpenRouter key, requests go directly under your account.
                    </span>
                  </p>
                  <div className="space-y-1.5">
                    <Label htmlFor="welcome-own-key">
                      Your OpenRouter API key (optional)
                    </Label>
                    <Input
                      id="welcome-own-key"
                      type="password"
                      value={apiKeyDraft}
                      onChange={(e) => setApiKeyDraft(e.target.value)}
                      placeholder={
                        aiKeyConfigured
                          ? "Key saved (enter a new one to replace)"
                          : "Leave blank to skip"
                      }
                    />
                  </div>
                </div>
              </div>
            )}

            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border pt-4">
              <div>
                {step > 1 && (
                  <Button
                    type="button"
                    variant="ghost"
                    onClick={() => setStep((s) => (s - 1) as 1 | 2 | 3)}
                  >
                    <ArrowLeft className="mr-1.5 h-4 w-4" aria-hidden={true} />
                    Back
                  </Button>
                )}
              </div>

              <div className="flex items-center gap-2">
                <Button type="button" variant="outline" onClick={handleSkip}>
                  Skip this step
                </Button>
                <Button type="button" onClick={handleNext}>
                  {step === 3 ? "Finish setup" : "Continue"}
                  <ArrowRight className="ml-1.5 h-4 w-4" aria-hidden={true} />
                </Button>
              </div>
            </div>
          </CardContent>
        </Card>
      )}
    </AppShell>
  );
}
