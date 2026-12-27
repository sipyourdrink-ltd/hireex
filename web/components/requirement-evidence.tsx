"use client";

import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import type { Locale } from "@/i18n";
import { EvidenceError, readEvidence, removeEvidence, writeEvidence, type EvidenceInput, type EvidenceLink,
  type EvidenceSnapshot, type Requirement } from "@/lib/job-evidence";
import copy from "@/messages/lanes/requirement-evidence.json";

type Edit = { requirement: Requirement; existing?: EvidenceLink; input: EvidenceInput; reviewed: boolean };
export function RequirementEvidence({ job, locale, onChanged, focusRequirement, readOnly = false }: {
  job: string; locale: Locale; onChanged?: () => void; focusRequirement?: string | null; readOnly?: boolean;
}) {
  const c = copy[locale];
  const [data, setData] = useState<EvidenceSnapshot | null>(null);
  const [edit, setEdit] = useState<Edit | null>(null);
  const [replacement, setReplacement] = useState<Record<string, string>>({});
  const [removeId, setRemoveId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<"error" | "stale" | "saved" | "removed" | null>(null);
  const [version, setVersion] = useState(0);
  const trigger = useRef<HTMLElement | null>(null);
  const field = useRef<HTMLInputElement>(null);
  const root = useRef<HTMLElement>(null);
  const mounted = useRef(false);
  const mutation = useRef(false);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => {
    const controller = new AbortController();
    readEvidence(job, controller.signal).then((next) => {
      if (!controller.signal.aborted) setData(next);
    }).catch(() => { if (!controller.signal.aborted) setNotice("error"); });
    return () => controller.abort();
  }, [job, version]);
  const focusedRequest = useRef<string | null>(null);
  useEffect(() => {
    if (data && focusRequirement && focusedRequest.current !== focusRequirement) {
      const heading = document.getElementById(`evidence-requirement-${focusRequirement}`);
      if (heading) {
        heading.focus();
        focusedRequest.current = focusRequirement;
      }
    }
  }, [data, focusRequirement]);
  const editing = edit !== null;
  useEffect(() => { if (editing) field.current?.focus(); }, [editing]);
  function restore() {
    requestAnimationFrame(() => (trigger.current?.isConnected ? trigger.current : root.current)?.focus());
  }
  function start(requirement: Requirement, existing?: EvidenceLink) {
    if (!data) return;
    trigger.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const defaults: EvidenceInput = { requirement_id: requirement.id, requirement_version: requirement.version,
      profile_version: data.profile_version, source_type: "profile_excerpt", attribution: "self_report",
      source_label: "", source_date: "", excerpt: "", verification_status: "unverified", gap: "", next_action: "" };
    if (existing) {
      for (const name of Object.keys(defaults) as (keyof EvidenceInput)[]) {
        if (!["requirement_id","requirement_version","profile_version"].includes(name)) {
          Object.assign(defaults, { [name]: existing[name] });
        }
      }
    }
    setNotice(null); setRemoveId(null); setEdit({ requirement, existing, input: defaults, reviewed: false });
  }
  function change<K extends keyof EvidenceInput>(key: K, value: EvidenceInput[K]) {
    if (edit) setEdit({ ...edit, input: { ...edit.input, [key]: value } });
  }
  async function mutate(action: () => Promise<void>, outcome: "saved" | "removed") {
    if (mutation.current) return;
    mutation.current = true;
    setBusy(true); setNotice(null);
    try {
      await action();
      onChanged?.();
      if (!mounted.current) return;
      setEdit(null); setRemoveId(null); setNotice(outcome); setVersion((v) => v + 1); restore();
    } catch (e) {
      if (!mounted.current) return;
      setNotice(e instanceof EvidenceError && e.status === 409 ? "stale" : "error");
      if (e instanceof EvidenceError && e.status === 409) setVersion((v) => v + 1);
    } finally { mutation.current = false; if (mounted.current) setBusy(false); }
  }
  const selection = "min-h-11 max-w-full rounded border px-2";
  function linkView(link: EvidenceLink, req?: Requirement) {
    return <div key={link.id} className="space-y-1 rounded border p-2">
          <p><bdi>{link.source_label}</bdi> · {c[link.source_type]} · {c[link.attribution]}</p>
          {link.excerpt && <p><q dir="auto">{link.excerpt}</q></p>}
          <p><time dir="ltr" dateTime={link.source_date}>{link.source_date}</time> · {c[link.verification_status]}</p>
          {!!link.review_reasons.length && <p>{c.needsReview} · {link.review_reasons.map((reason) =>
            c[reason as keyof typeof c] ?? reason).join(" · ")}</p>}
          {link.gap && <p>{c.gap} · <bdi>{link.gap}</bdi></p>}
          {link.next_action && <p>{c.next_action} · <bdi>{link.next_action}</bdi></p>}
          {!readOnly && <div className="flex flex-wrap gap-2">
            {!req && data?.requirements.length ? <label>{c.reassign}
              <select className={selection} value={replacement[link.id] ?? ""} onChange={(e) =>
                setReplacement({ ...replacement, [link.id]: e.target.value })}>
                <option value="">{c.choose}</option>
                {data.requirements.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}
              </select>
            </label> : null}
            <Button variant="outline" disabled={busy || (!req && !replacement[link.id])} onClick={() => {
              const target = req ?? data?.requirements.find((item) => item.id === replacement[link.id]);
              if (target) start(target, link);
            }}>{c.edit}</Button>
            <Button variant="ghost" disabled={busy} onClick={(e) => { trigger.current = e.currentTarget; setRemoveId(link.id); }}>{c.remove}</Button>
            {removeId === link.id && <>
              <Button variant="destructive" disabled={busy} onClick={() => void mutate(() => removeEvidence(job, link), "removed")}>{c.confirm}</Button>
              <Button variant="ghost" onClick={() => { setRemoveId(null); restore(); }}>{c.cancel}</Button>
            </>}
          </div>}
        </div>;
  }
  const orphans = data?.links.filter((link) => !data.requirements.some((item) => item.id === link.requirement_id)) ?? [];
  return <section ref={root} tabIndex={-1} data-testid="requirement-evidence" aria-label={c.title} className="min-w-0 space-y-3 [overflow-wrap:anywhere]">
    <h3 className="font-semibold">{c.title}</h3>
    {notice && <p role={notice === "error" || notice === "stale" ? "alert" : "status"}>{c[notice]}</p>}
    {!data && !notice ? <p aria-busy="true">{c.loading}</p> : null}
    {notice === "error" && <Button variant="outline" onClick={() => { setNotice(null); setVersion((v) => v + 1); }}>{c.retry}</Button>}
    {data && !data.requirements.length && <p>{c.empty}</p>}
    {data?.requirements.map((req) => {
      const links = data.links.filter((item) => item.requirement_id === req.id);
      return <article key={req.id} className="space-y-2 border-b pb-3">
        <h4 id={`evidence-requirement-${req.id}`} tabIndex={-1} className="font-medium"><bdi>{req.label}</bdi></h4>
        {!links.length && <p>{c.unknown}</p>}
        {links.map((link) => linkView(link, req))}
        {!readOnly && <Button variant="outline" disabled={busy} onClick={() => start(req)}
          aria-label={`${c.add} · ${req.label}`}>{c.add}</Button>}
      </article>;
    })}
    {orphans.length > 0 && <section><h4>{c.previous}</h4>{orphans.map((link) => <article key={link.id}>
      <p><bdi>{link.requirement_label}</bdi></p>{linkView(link)}
    </article>)}</section>}
    {!readOnly && edit && <form aria-label={c.form} className="grid min-w-0 gap-2 rounded border p-3"
      onSubmit={(e) => { e.preventDefault(); void mutate(() => writeEvidence(job, edit.input, edit.existing, edit.reviewed), "saved"); }}>
      <h4>{c.form} · <bdi>{edit.requirement.label}</bdi></h4>
      <label>{c.source_label}<input ref={field} className={selection + " block w-full"} required dir="auto" value={edit.input.source_label} onChange={(e) => change("source_label",e.target.value)} /></label>
      <label>{c.excerpt}<textarea className={selection + " block w-full"} required={edit.input.source_type === "profile_excerpt"} dir="auto" value={edit.input.excerpt} onChange={(e) => change("excerpt",e.target.value)} /></label>
      <label>{c.source_date}<input type="date" required className={selection + " block"} value={edit.input.source_date} onChange={(e) => change("source_date",e.target.value)} /></label>
      {(["source_type","attribution","verification_status"] as const).map((key) => <label key={key}>{c[key]}
        <select className={selection + " block"} value={edit.input[key]} onChange={(e) => change(key,e.target.value as EvidenceInput[typeof key])}>
          {(key === "source_type" ? ["profile_excerpt","artifact","work_sample"] as const : key === "attribution" ? ["self_report","external_reference"] as const : ["unverified","verified"] as const).map((v) => <option key={v} value={v}>{c[v]}</option>)}
        </select>
      </label>)}
      {(["gap","next_action"] as const).map((key) => <label key={key}>{c[key]}
        <input className={selection + " block w-full"} dir="auto" value={edit.input[key]} onChange={(e) => change(key,e.target.value)} />
      </label>)}
      {edit.existing && <label className="flex min-h-11 items-center gap-2">
        <input type="checkbox" required={
          edit.existing.profile_version !== edit.input.profile_version ||
          edit.existing.requirement_id !== edit.input.requirement_id ||
          edit.existing.requirement_version !== edit.input.requirement_version
        } checked={edit.reviewed} onChange={(e) => setEdit({ ...edit, reviewed: e.target.checked })} />
        {c.reviewed}
      </label>}
      <div className="flex flex-wrap gap-2">
        <Button disabled={busy || notice === "stale"} type="submit">{c.save}</Button>
        <Button variant="outline" type="button" disabled={busy} onClick={() => { setEdit(null); setNotice(null); restore(); }}>{c.cancel}</Button>
      </div>
    </form>}
  </section>;
}
