import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { JobDrawer, evaluationToDrawerDetails } from "@/components/job-drawer";
import type { JobEvaluation } from "@/lib/jobs-api";
import { RequirementEvidence } from "@/components/requirement-evidence";
import type { EvidenceInput, EvidenceLink } from "@/lib/job-evidence";
import copy from "@/messages/lanes/requirement-evidence.json";
import { evidence, posting, requirement } from "./fixtures/review-jobs";

const c = copy.en;
const url = "/api/jobs/"+posting.id+"/evidence";
afterEach(() => vi.unstubAllGlobals());

it("keeps long requirements in headings and distinct accessible action names", async () => {
  const labels = ["Backend experience ".repeat(12).trim(), "תשתיות ".repeat(25).trim()];
  const requirements = labels.map((label, i) => ({ ...requirement, id: String(i), label }));
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({ profile_version: 2, requirements, links: [] })));
  render(<RequirementEvidence job={posting.id} locale="en" />);
  for (const label of labels) {
    const button = await screen.findByRole("button", { name: `${c.add} · ${label}` });
    expect(screen.getByRole("heading", { name: label })).toBeVisible();
    expect(button).toHaveTextContent(new RegExp(`^${c.add}$`));
  }
});
it("links real requirements without a score, explicitly records external attribution and requires confirmation for removal", async () => {
  let links: EvidenceLink[] = [];
  const requests: [string,string,Record<string,unknown> | null][] = [];
  vi.stubGlobal("fetch",vi.fn(async (target: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const payload = init?.body ? JSON.parse(String(init.body)) : null;
    requests.push([target, method, payload]);
    if (method === "GET") return Response.json({profile_version:2,requirements:[requirement],links});
    if (method === "DELETE") { links=[]; return new Response(null,{status:204}); }
    links=[{ ...evidence,...payload,review_reasons:[],revision:1 }];
    return Response.json(links[0],{status:201});
  }));
  render(<RequirementEvidence job={posting.id} locale="en" />);
  const user=userEvent.setup();
  expect(await screen.findByText(c.unknown)).toBeVisible();
  await user.click(screen.getByRole("button",{name:new RegExp(c.add)}));
  const source=screen.getByRole("textbox",{name:c.source_label});
  expect(source).toHaveFocus();
  await user.type(source,"Synthetic external project");
  await user.selectOptions(screen.getByLabelText(c.source_type),"artifact");
  await user.selectOptions(screen.getByLabelText(c.attribution),"external_reference");
  fireEvent.change(screen.getByLabelText(c.source_date),{target:{value:"2026-12-07"}});
  expect(screen.getByLabelText(c.verification_status)).toHaveValue("unverified");
  await user.click(screen.getByRole("button",{name:c.save}));
  expect(await screen.findByText("Synthetic external project")).toBeVisible();
  expect(requests.find(([,method])=>method==="POST")?.[2]).toMatchObject({
    requirement_id:requirement.id,requirement_version:requirement.version,profile_version:2,
    excerpt:"",source_type:"artifact",attribution:"external_reference",verification_status:"unverified",
  } satisfies Partial<EvidenceInput>);
  await user.click(screen.getByRole("button",{name:c.remove}));
  expect(requests.filter(([,method])=>method==="DELETE")).toHaveLength(0);
  await user.click(screen.getByRole("button",{name:c.confirm}));
  expect(await screen.findByText(c.removed)).toBeVisible();
  await waitFor(()=>expect(screen.getByText(c.unknown)).toBeVisible());
  expect(requests.every(([path])=>path===url || path===url+"/proof")).toBe(true);
});

it("keeps a stale link editable until its changed profile has been reviewed", async () => {
  const writes: RequestInit[] = [];
  vi.stubGlobal("fetch", vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.method === "PUT") writes.push(init);
    return Response.json({ profile_version: 3, requirements: [requirement],
      links: [{ ...evidence, profile_version: 2, review_reasons: ["profile_changed"] }] });
  }));
  render(<RequirementEvidence job={posting.id} locale="en" />);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: c.edit }));
  const check = screen.getByRole("checkbox", { name: c.reviewed });
  expect(check).toBeRequired();
  await user.click(screen.getByRole("button", { name: c.save }));
  expect(writes).toHaveLength(0);
  expect(screen.getByLabelText(c.excerpt)).toHaveValue(evidence.excerpt);
  await user.click(check);
  await user.click(screen.getByRole("button", { name: c.save }));
  expect(writes).toHaveLength(1);
  expect(JSON.parse(String(writes[0].body))).toMatchObject({ profile_version: 3, reviewed: true });
});

it("preserves the draft on revision conflict and displays detached old evidence as needing review", async () => {
  const requests: RequestInit[] = [];
  let removed = false;
  vi.stubGlobal("fetch",vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.method === "PUT") { requests.push(init); removed=true; return new Response(null,{status:409}); }
    return Response.json({ profile_version:2,requirements:removed?[]:[requirement],
      links:[{...evidence,review_reasons:removed?["requirement_removed"]:["source_edited"]}]});
  }));
  render(<RequirementEvidence job={posting.id} locale="en" />);
  const user=userEvent.setup();
  expect(await screen.findByTestId("requirement-evidence")).toBeVisible();
  await waitFor(() => expect(screen.getByTestId("requirement-evidence")).toHaveTextContent(c.needsReview));
  await user.click(screen.getByRole("button",{name:c.edit}));
  await user.click(screen.getByRole("checkbox",{name:c.reviewed}));
  await user.click(screen.getByRole("button",{name:c.save}));
  expect(await screen.findByRole("alert")).toHaveTextContent(c.stale);
  expect(screen.getByRole("button",{name:c.save})).toBeDisabled();
  expect(screen.getByLabelText(c.excerpt)).toHaveValue(evidence.excerpt);
  expect(await screen.findByText(c.previous)).toBeVisible();
  expect(screen.getByTestId("requirement-evidence")).toHaveTextContent(c.requirement_removed);
  expect(JSON.parse(String(requests[0].body))).toMatchObject({expected_revision:1,reviewed:true});
  expect(requests).toHaveLength(1);
});

it("opens the exact requirement from Match when the detail contains current evidence IDs", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({
    profile_version: 2, requirements: [requirement], links: [{ ...evidence, review_reasons: [] }],
  })));
  const evaluation: JobEvaluation = {
    posting_id: posting.id, profile_version: 2, score: 70, raw_score: 70, model_fit: 70, freshness: 70,
    criteria: [{ name: requirement.label, met: true, note: "", requirement_id: requirement.id, evidence_ids: [evidence.id] }],
    evidence: [], missing_requirements: [], reasoning: "", tailoring: "", model: "test", provider: "local", updated_at: "2026-12-07",
  };
  render(<JobDrawer job={posting} details={evaluationToDrawerDetails("en", evaluation)} locale="en" initialTab="match"
    previousJobId={null} nextJobId={null} onOpenJobChange={vi.fn()} onRowAction={vi.fn()} />);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: /Show all/ }));
  await user.click(screen.getByRole("button", { name: "Evidence (1)" }));
  expect(await screen.findByText(evidence.source_label)).toBeVisible();
  expect(screen.getByRole("heading", { name: requirement.label })).toHaveFocus();
});
