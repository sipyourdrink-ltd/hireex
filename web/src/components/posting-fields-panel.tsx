"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { ChevronDown, ChevronUp, RefreshCw, Save } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  fetchPostingFields,
  rerunAllPostingFields,
  rerunPostingFields,
  savePostingFieldCorrection,
} from "@/lib/api-client";
import type { PostingFieldsPayload } from "@/lib/types";
import { useWorkspace } from "@/lib/workspace-context";

const FIELD_LABELS: { key: string; label: string }[] = [
  { key: "role_title", label: "Role title" },
  { key: "company_title", label: "Company" },
  { key: "role_location", label: "Location" },
  { key: "work_type", label: "Work mode" },
  { key: "salary_min", label: "Salary minimum" },
  { key: "salary_max", label: "Salary maximum" },
  { key: "salary_currency", label: "Salary currency" },
  { key: "keywords_extracted", label: "Keywords" },
];

interface PostingFieldsPanelProps {
  postingId: number;
  postingText: string;
}

export function PostingFieldsPanel({
  postingId,
  postingText,
}: PostingFieldsPanelProps) {
  const { aiConfigured } = useWorkspace();
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<PostingFieldsPayload | null>(null);
  const [editKey, setEditKey] = useState<string | null>(null);
  const [editValue, setEditValue] = useState("");
  const [statusNote, setStatusNote] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    fetchPostingFields(postingId, aiConfigured).then((res) => {
      if (active) setData(res);
    });
    return () => {
      active = false;
    };
  }, [postingId, aiConfigured]);

  const handleSaveCorrection = async (fieldKey: string) => {
    const parsedVal: unknown =
      fieldKey === "salary_min" || fieldKey === "salary_max"
        ? editValue.trim()
          ? Number(editValue.trim())
          : null
        : fieldKey === "keywords_extracted"
          ? editValue
              .split(",")
              .map((s) => s.trim())
              .filter(Boolean)
          : editValue.trim() || null;

    const res = await savePostingFieldCorrection(postingId, {
      [fieldKey]: parsedVal,
      posting_text: postingText,
    });
    if (res.ok && res.data) {
      setData(res.data);
    } else if (data) {
      setData({
        ...data,
        fields: {
          ...data.fields,
          [fieldKey]: parsedVal as string | number | string[] | null,
        },
        user_overridden_fields: [
          ...new Set([...data.user_overridden_fields, fieldKey]),
        ],
      });
    }
    setEditKey(null);
    setStatusNote(
      "Correction saved. Future structuring runs will keep your value.",
    );
  };

  const handleRerunOne = async () => {
    const res = await rerunPostingFields(postingId, postingText);
    if (res.ok && res.data) {
      setData(res.data);
      setStatusNote("Structured fields updated for this posting.");
    } else {
      setStatusNote(
        aiConfigured
          ? "Could not reach the backend to re-run structuring right now."
          : "No AI model is configured. Turn on a local model or add your own key in Sources & AI first.",
      );
    }
  };

  const handleRerunAll = async () => {
    const res = await rerunAllPostingFields();
    setStatusNote(
      res.ok && res.message
        ? res.message
        : aiConfigured
          ? "Could not reach the backend to re-run all postings right now."
          : "No AI model is configured. Turn on a local model or add your own key in Sources & AI first.",
    );
  };

  return (
    <section
      aria-label="Structured posting fields"
      className="rounded-lg border border-border bg-muted/30 p-4"
    >
      <div className="flex items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-foreground">
            Structured fields
          </h2>
          <p className="text-xs text-muted-foreground">
            Extracted from the posting text only (never your CV or notes).
          </p>
        </div>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
        >
          {open ? (
            <>
              Hide fields
              <ChevronUp className="ml-1 h-4 w-4" aria-hidden={true} />
            </>
          ) : (
            <>
              Show fields
              <ChevronDown className="ml-1 h-4 w-4" aria-hidden={true} />
            </>
          )}
        </Button>
      </div>

      {open && data && (
        <div className="mt-4 space-y-4 border-t border-border pt-3 text-sm">
          {data.status_message && (
            <p className="rounded-md bg-muted px-3 py-2 text-xs text-muted-foreground">
              {data.status_message}{" "}
              {data.status === "no_model" && (
                <Link
                  href="/sources"
                  className="text-foreground underline underline-offset-4 hover:text-primary"
                >
                  Open Sources &amp; AI
                </Link>
              )}
            </p>
          )}

          {statusNote && (
            <p role="status" aria-live="polite" className="text-xs font-medium text-foreground">
              {statusNote}
            </p>
          )}

          <dl className="space-y-2.5">
            {FIELD_LABELS.map(({ key, label }) => {
              const rawVal = data.fields[key];
              const displayVal = Array.isArray(rawVal)
                ? rawVal.join(", ")
                : rawVal !== null && rawVal !== undefined && rawVal !== ""
                  ? String(rawVal)
                  : "Unknown";
              const isOverridden = data.user_overridden_fields.includes(key);
              const quote = data.evidence[key];

              return (
                <div
                  key={key}
                  className="rounded-md border border-border bg-card px-3 py-2"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <dt className="text-xs text-muted-foreground">
                        {label}
                        {isOverridden && (
                          <span className="ml-1.5 font-medium text-primary">
                            (Corrected by you)
                          </span>
                        )}
                      </dt>
                      <dd className="font-medium text-foreground">
                        {displayVal}
                      </dd>
                    </div>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      onClick={() => {
                        setEditKey(key);
                        setEditValue(displayVal === "Unknown" ? "" : displayVal);
                      }}
                    >
                      Correct
                    </Button>
                  </div>

                  {quote && !isOverridden && (
                    <p className="mt-1 text-xs text-muted-foreground">
                      From text: &ldquo;{quote}&rdquo;
                    </p>
                  )}

                  {editKey === key && (
                    <div className="mt-2 flex items-end gap-2">
                      <div className="flex-1 space-y-1">
                        <Label htmlFor={`correct-${key}`} className="text-xs">
                          New value for {label}
                        </Label>
                        <Input
                          id={`correct-${key}`}
                          value={editValue}
                          onChange={(e) => setEditValue(e.target.value)}
                        />
                      </div>
                      <Button
                        type="button"
                        size="sm"
                        onClick={() => void handleSaveCorrection(key)}
                      >
                        <Save className="mr-1 h-3.5 w-3.5" aria-hidden={true} />
                        Save
                      </Button>
                    </div>
                  )}
                </div>
              );
            })}
          </dl>

          <div className="flex flex-wrap items-center gap-2 pt-1">
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => void handleRerunOne()}
            >
              <RefreshCw className="mr-1.5 h-3.5 w-3.5" aria-hidden={true} />
              Re-run for this posting
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => void handleRerunAll()}
            >
              Re-run all postings
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}
