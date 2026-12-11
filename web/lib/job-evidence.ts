import { API_BASE } from "@/lib/api-base";

export type Requirement = { id: string; version: string; label: string; evidence_ids: string[] };
export type EvidenceInput = {
  requirement_id: string; requirement_version: string; profile_version: number;
  source_type: "profile_excerpt" | "artifact" | "work_sample";
  attribution: "self_report" | "external_reference"; source_label: string; excerpt: string;
  source_date: string; verification_status: "unverified" | "verified"; gap: string; next_action: string;
};
export type EvidenceLink = EvidenceInput & {
  id: string; revision: number; requirement_label: string; review_reasons: string[];
};
export type EvidenceSnapshot = { profile_version: number; requirements: Requirement[]; links: EvidenceLink[] };
export class EvidenceError extends Error {
  constructor(public readonly status: number) { super("Evidence request failed"); }
}
const base = (job: string) => `${API_BASE}/jobs/${encodeURIComponent(job)}/evidence`;
function record(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}
function strings(value: unknown): value is string[] { return Array.isArray(value) && value.every((s) => typeof s === "string"); }

export async function readEvidence(job: string, signal?: AbortSignal): Promise<EvidenceSnapshot> {
  const r = await fetch(base(job), { cache: "no-store", signal });
  if (!r.ok) throw new EvidenceError(r.status);
  const data: unknown = await r.json();
  if (!record(data) || !Number.isInteger(data.profile_version) || !Array.isArray(data.requirements) ||
    !data.requirements.every((req) => record(req) && ["id","version","label"].every((k) => typeof req[k] === "string") && strings(req.evidence_ids)) ||
    !Array.isArray(data.links) || !data.links.every((link) => record(link) && Number.isInteger(link.revision) && Number.isInteger(link.profile_version) &&
      ["profile_excerpt","artifact","work_sample"].includes(String(link.source_type)) &&
      ["self_report","external_reference"].includes(String(link.attribution)) &&
      ["verified","unverified"].includes(String(link.verification_status)) &&
      ["id","requirement_id","requirement_label","requirement_version","source_type","attribution","source_label","excerpt","source_date","verification_status","gap","next_action"].every((k) => typeof link[k] === "string") && strings(link.review_reasons))) {
    throw new EvidenceError(502);
  }
  return data as EvidenceSnapshot;
}

export async function writeEvidence(job: string, input: EvidenceInput, existing?: EvidenceLink, reviewed = false): Promise<void> {
  const r = await fetch(base(job) + (existing ? "/" + encodeURIComponent(existing.id) : ""), {
    method: existing ? "PUT" : "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(existing ? { ...input, expected_revision: existing.revision, reviewed } : input),
  });
  if (!r.ok) throw new EvidenceError(r.status);
}
export async function removeEvidence(job: string, link: EvidenceLink): Promise<void> {
  const r = await fetch(base(job) + "/" + encodeURIComponent(link.id), { method: "DELETE" });
  if (!r.ok) throw new EvidenceError(r.status);
}
