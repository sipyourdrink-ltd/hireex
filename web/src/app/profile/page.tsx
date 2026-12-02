"use client";

import React, { useEffect, useState } from "react";
import { Lock, Save } from "lucide-react";

import { AppShell } from "@/components/app-shell";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { fetchProfile, saveProfile } from "@/lib/api-client";
import { SAMPLE_PROFILE } from "@/lib/sample-data";
import type { CandidateProfileData } from "@/lib/types";

function toCsv(items: string[]): string {
  return items.join(", ");
}

function fromCsv(raw: string): string[] {
  return raw
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

export default function ProfilePage() {
  const [profile, setProfile] = useState<CandidateProfileData>(SAMPLE_PROFILE);
  const [isSample, setIsSample] = useState(true);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let active = true;
    fetchProfile().then((res) => {
      if (!active) return;
      setProfile(res.profile);
      setIsSample(res.is_sample);
    });
    return () => {
      active = false;
    };
  }, []);

  const handleSave = async () => {
    setSaving(true);
    const res = await saveProfile(profile);
    setSaving(false);
    setStatusMessage(res.message);
  };

  return (
    <AppShell
      title="Profile"
      description="Inspect and correct what Hireex understands from your CV. Only job-related fields are stored."
      isSample={isSample}
      primaryAction={
        <Button type="button" size="sm" onClick={handleSave} disabled={saving}>
          <Save className="mr-1.5 h-4 w-4" aria-hidden={true} />
          {saving ? "Saving..." : "Save profile"}
        </Button>
      }
    >
      <p className="flex items-center gap-2 rounded-lg border border-border bg-muted px-4 py-3 text-sm text-muted-foreground">
        <Lock className="h-4 w-4 shrink-0 text-primary" aria-hidden={true} />
        <span>
          Hireex never asks for or stores health, personality, or psychological
          information. You can edit or export every field below at any time.
        </span>
      </p>

      {statusMessage && (
        <p role="status" aria-live="polite" className="text-sm font-medium text-foreground">
          {statusMessage}
        </p>
      )}

      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Role positioning</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="space-y-1.5">
              <Label htmlFor="profile-identity">Headline</Label>
              <Input
                id="profile-identity"
                value={profile.candidateProfile.identity}
                onChange={(e) =>
                  setProfile((p) => ({
                    ...p,
                    candidateProfile: {
                      ...p.candidateProfile,
                      identity: e.target.value,
                    },
                  }))
                }
              />
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="profile-summary">Summary</Label>
              <Textarea
                id="profile-summary"
                rows={4}
                value={profile.candidateProfile.summary}
                onChange={(e) =>
                  setProfile((p) => ({
                    ...p,
                    candidateProfile: {
                      ...p.candidateProfile,
                      summary: e.target.value,
                    },
                  }))
                }
              />
            </div>

            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-1.5">
                <Label htmlFor="profile-years">Years of experience</Label>
                <Input
                  id="profile-years"
                  type="number"
                  min={0}
                  max={60}
                  value={profile.candidateProfile.total_years}
                  onChange={(e) =>
                    setProfile((p) => ({
                      ...p,
                      candidateProfile: {
                        ...p.candidateProfile,
                        total_years: Number(e.target.value) || 0,
                      },
                    }))
                  }
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="profile-target-roles">
                  Target roles (comma-separated)
                </Label>
                <Input
                  id="profile-target-roles"
                  value={toCsv(profile.candidateProfile.target_roles)}
                  onChange={(e) =>
                    setProfile((p) => ({
                      ...p,
                      candidateProfile: {
                        ...p.candidateProfile,
                        target_roles: fromCsv(e.target.value),
                      },
                    }))
                  }
                />
              </div>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="text-base">Skills and domains</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="space-y-1.5">
              <Label htmlFor="profile-core-skills">Core tools &amp; skills</Label>
              <Input
                id="profile-core-skills"
                value={toCsv(profile.core.tools)}
                onChange={(e) =>
                  setProfile((p) => ({
                    ...p,
                    core: { tools: fromCsv(e.target.value) },
                  }))
                }
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="profile-secondary-skills">Secondary skills</Label>
              <Input
                id="profile-secondary-skills"
                value={toCsv(profile.secondary.tools)}
                onChange={(e) =>
                  setProfile((p) => ({
                    ...p,
                    secondary: { tools: fromCsv(e.target.value) },
                  }))
                }
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="profile-preferred-domains">
                Preferred domains
              </Label>
              <Input
                id="profile-preferred-domains"
                value={toCsv(profile.preferences.preferred_domains)}
                onChange={(e) =>
                  setProfile((p) => ({
                    ...p,
                    preferences: {
                      ...p.preferences,
                      preferred_domains: fromCsv(e.target.value),
                    },
                  }))
                }
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="profile-avoid-domains">Domains to avoid</Label>
              <Input
                id="profile-avoid-domains"
                value={toCsv(profile.preferences.avoid_domains)}
                onChange={(e) =>
                  setProfile((p) => ({
                    ...p,
                    preferences: {
                      ...p.preferences,
                      avoid_domains: fromCsv(e.target.value),
                    },
                  }))
                }
              />
            </div>
          </CardContent>
        </Card>

        <Card className="lg:col-span-2">
          <CardHeader>
            <CardTitle className="text-base">
              Work modes, geography, and hard dealbreakers
            </CardTitle>
          </CardHeader>
          <CardContent className="grid gap-6 sm:grid-cols-2">
            <div className="space-y-4">
              <div className="space-y-1.5">
                <Label htmlFor="profile-geo">Preferred geography</Label>
                <Input
                  id="profile-geo"
                  value={profile.constraints.geography.preferred}
                  onChange={(e) =>
                    setProfile((p) => ({
                      ...p,
                      constraints: {
                        ...p.constraints,
                        geography: {
                          ...p.constraints.geography,
                          preferred: e.target.value,
                        },
                      },
                    }))
                  }
                />
              </div>

              <div className="space-y-1.5">
                <Label htmlFor="profile-work-modes">
                  Preferred work modes
                </Label>
                <Input
                  id="profile-work-modes"
                  value={toCsv(profile.constraints.preferred_work_modes)}
                  onChange={(e) =>
                    setProfile((p) => ({
                      ...p,
                      constraints: {
                        ...p.constraints,
                        preferred_work_modes: fromCsv(e.target.value),
                      },
                    }))
                  }
                />
              </div>
            </div>

            <fieldset className="space-y-3">
              <legend className="text-sm font-medium text-foreground">
                Hard dealbreakers
              </legend>
              {(
                [
                  ["on_call_24x7", "Exclude 24/7 on-call rotations"],
                  [
                    "onsite_no_remote_option",
                    "Exclude on-site roles with no remote option",
                  ],
                  ["defense_classified", "Exclude classified defense work"],
                  ["security_clearance", "Exclude security-clearance roles"],
                ] as const
              ).map(([key, label]) => (
                <div key={key} className="flex items-center gap-2.5">
                  <Checkbox
                    id={`hardno-${key}`}
                    checked={Boolean(profile.hard_no[key])}
                    onCheckedChange={(checked) =>
                      setProfile((p) => ({
                        ...p,
                        hard_no: { ...p.hard_no, [key]: Boolean(checked) },
                      }))
                    }
                  />
                  <Label htmlFor={`hardno-${key}`} className="text-sm">
                    {label}
                  </Label>
                </div>
              ))}
            </fieldset>
          </CardContent>
        </Card>
      </div>
    </AppShell>
  );
}
