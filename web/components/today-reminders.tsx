"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import type { Locale } from "@/i18n";
import type { JobPostingDTO } from "@/lib/jobs-api";
import { rememberReply, remindOn } from "@/lib/today-action";
import strings from "@/messages/lanes/today-action.json";

export function TodayFollowup({ ownerId, job, locale }: {
  ownerId?: string; job: Pick<JobPostingDTO, "id" | "action">; locale: Locale;
}) {
  const [date, setDate] = useState("");
  const [saved, setSaved] = useState(false);
  const c = strings[locale];
  if (!ownerId || !["applied", "interview", "offer"].includes(job.action)) return null;
  return <details>
    <summary className="inline-flex min-h-11 cursor-pointer items-center">{c.schedule}</summary>
    <label className="flex flex-wrap items-center gap-2">{c.date}
      <input type="date" value={date} onChange={(e) => { setDate(e.target.value); setSaved(false); }} />
    </label>
    <Button type="button" variant="outline" className="min-h-11" disabled={!date} onClick={() => setSaved(remindOn(ownerId, job.id, date))}>{c.keep}</Button>
    {saved && <p role="status">{c.saved}</p>}
  </details>;
}
export function TodayReplyButton({ ownerId, jobId, locale }: { ownerId?: string; jobId: string; locale: Locale }) {
  const [saved, setSaved] = useState(false);
  if (!ownerId) return null;
  return <>
    <Button type="button" variant="outline" className="min-h-11" onClick={() => setSaved(rememberReply(ownerId, jobId))}>{strings[locale].saveReply}</Button>
    {saved && <p role="status">{strings[locale].saved}</p>}
  </>;
}
