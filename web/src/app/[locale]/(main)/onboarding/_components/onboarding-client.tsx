/* Single-page onboarding client (MT-290..MT-299).
 *
 * Replaces the deleted 909-line wizard. Three phases — dropzone,
 * parse-status, parsed-review — render in the same scroll position so
 * the user never sees a step transition. The 5-step state machine
 * (Welcome / Upload / Parsing / Direction / Confirm) is gone:
 *
 *   - MT-290 — single page, no Stepper.
 *   - MT-291 — no per-file opt-out checkboxes.
 *   - MT-292 — autodetected archetype renders inline on parsed-review.
 *   - MT-293 — visual-parser DAG replaced by a live timer strip.
 *   - MT-294 — no Confirm screen with model name / token cost / JSON
 *     textarea.
 *   - MT-295 — no Skip button on any screen. Tab-close is the escape.
 *   - MT-296 — extract failure mounts an in-place paste-text fallback.
 *   - MT-297 — dropzone copy switches on (pointer: coarse).
 *   - MT-298 — parsed draft + wizard answers autosave to localStorage.
 *   - MT-299 — parsed-review free-tier rows have no UpgradeAnchor;
 *     post-finalize parking screen has no upsell tile either.
 */
"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";

import { ParseStatus } from "@/components/onboarding/parse-status";
import {
  type ArchetypeSlug,
  autoProfile,
  type AutoProfileResponse,
  type CandidateProfile,
  classifyArchetype,
  finalizeOnboarding,
  putOnboarding,
} from "@/lib/api";
import { useCurrentUser } from "@/lib/auth";

import { Dropzone } from "./dropzone";
import { ExtractFailure } from "./extract-failure";
import { ParsedReview } from "./parsed-review";
import {
  deriveLegacyWorkMode,
  EMPTY_WIZARD_VALUE,
  splitTargets,
  type TwoQuestionWizardValue,
} from "./two-question-wizard";

type Phase = "drop" | "parsing" | "review" | "extract_failure" | "submitting";

type DraftSnapshot = {
  profile: CandidateProfile;
  archetype: ArchetypeSlug | null;
  wizardValue: TwoQuestionWizardValue;
  /** Last write timestamp (used by quick-resume hints — not the TTL anchor). */
  savedAt: number;
  /** MT-534: TTL anchor pinned to the FIRST save so a long-lived tab cannot
   *  keep a 25-hour-old draft alive forever. */
  firstSavedAt?: number;
};

const STORAGE_PREFIX = "hireex.onboarding.v1.";
const TTL_MS = 24 * 60 * 60 * 1000;

function storageKey(userId: string | null | undefined): string | null {
  if (!userId) return null;
  return `${STORAGE_PREFIX}${userId}`;
}

/** MT-534: scrub every other ``hireex.onboarding.v1.*`` slot whose suffix
 *  does not match the active user. Catches the shared-device leak: user A
 *  drafts → logs out → user B logs in on the same browser, would otherwise
 *  see A's draft persist forever in DevTools / LocalStorage Inspector. */
function purgeForeignDrafts(currentKey: string | null): void {
  if (typeof window === "undefined") return;
  try {
    const keysToDrop: string[] = [];
    for (let i = 0; i < window.localStorage.length; i += 1) {
      const key = window.localStorage.key(i);
      if (!key) continue;
      if (!key.startsWith(STORAGE_PREFIX)) continue;
      if (key === currentKey) continue;
      keysToDrop.push(key);
    }
    for (const key of keysToDrop) window.localStorage.removeItem(key);
  } catch {
    /* localStorage quota / disabled — non-fatal. */
  }
}

function readDraft(key: string): DraftSnapshot | null {
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as DraftSnapshot;
    if (typeof parsed.savedAt !== "number") return null;
    // MT-534: TTL is "24 h since FIRST save", not "since last save".
    // Without this a user editing a draft on hour 25 wrote a fresh
    // ``savedAt`` and the draft never expired. Honour the older anchor
    // when both are present.
    const anchor =
      typeof parsed.firstSavedAt === "number"
        ? Math.min(parsed.firstSavedAt, parsed.savedAt)
        : parsed.savedAt;
    if (Date.now() - anchor > TTL_MS) {
      window.localStorage.removeItem(key);
      return null;
    }
    // MT-975: in-place migrate the wizard value shape. Pre-MT-975
    // drafts wrote ``workMode: WorkMode | null``; the wizard now
    // uses ``workModes: WorkMode[]``. Map ``null`` / ``"any"`` to
    // the empty array (= "any" semantically), any other singleton
    // becomes ``[mode]``. Safe even if both fields exist (the array
    // wins).
    const legacy = parsed.wizardValue as
      | (typeof parsed.wizardValue & { workMode?: string | null })
      | undefined;
    if (legacy && !Array.isArray(legacy.workModes)) {
      const single = legacy.workMode;
      legacy.workModes =
        typeof single === "string" && single.length > 0 && single !== "any"
          ? ([single] as DraftSnapshot["wizardValue"]["workModes"])
          : [];
      delete legacy.workMode;
    }
    return parsed;
  } catch {
    return null;
  }
}

export function OnboardingClient() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const qc = useQueryClient();
  const { user } = useCurrentUser();

  // MT-939: ``?initial=blank`` is the dropzone's "Fill in by hand →"
  // affordance for users without a résumé file. Pre-MT-939 the link
  // pointed at ``/settings/profile?initial=blank`` (404 since T-508
  // deleted the engineering profile tab); now the same surface seeds
  // an empty profile and skips straight to the parsed-review pane so
  // the user can author every field by hand.
  const blankFlag = searchParams.get("initial") === "blank";

  const [phase, setPhase] = useState<Phase>("drop");
  const [profile, setProfile] = useState<CandidateProfile | null>(null);
  const [archetype, setArchetype] = useState<ArchetypeSlug | null>(null);
  const [wizardValue, setWizardValue] = useState<TwoQuestionWizardValue>(
    EMPTY_WIZARD_VALUE,
  );
  const [resumed, setResumed] = useState(false);
  const [failureKind, setFailureKind] = useState<string | null>(null);
  const hydratedRef = useRef(false);

  const sk = useMemo(() => storageKey(user?.user_id), [user?.user_id]);

  // MT-298 + MT-534: hydrate the draft once the user id is known. Pre-MT-534
  // ``hydratedRef`` could flip ``true`` on the first render where ``sk``
  // was null (auth dependency still loading) and the effect short-
  // circuited forever — the user's real draft never loaded. Now we wait
  // for ``sk`` to be non-null before considering hydration done. While we're
  // here we also wipe every other onboarding slot so a shared browser
  // does not retain user A's draft after user B signs in.
  //
  // MT-939: when the dropzone link arrived with ``?initial=blank`` and
  // no localStorage draft exists, seed an empty profile so the user
  // lands on the manual-edit pane instead of the upload affordance.
  useEffect(() => {
    if (!sk) return;
    if (hydratedRef.current) return;
    purgeForeignDrafts(sk);
    const draft = readDraft(sk);
    if (!draft) {
      hydratedRef.current = true;
      if (blankFlag) {
        setProfile({});
        setArchetype(null);
        setWizardValue(EMPTY_WIZARD_VALUE);
        setResumed(false);
        setPhase("review");
      }
      return;
    }
    setProfile(draft.profile);
    setArchetype(draft.archetype);
    setWizardValue(draft.wizardValue);
    setResumed(true);
    setPhase("review");
    hydratedRef.current = true;
  }, [sk, blankFlag]);

  // Umami goal — fire ``app-first-session`` once per browser tab when the
  // onboarding shell mounts after a magic-link sign-in. Dedup via
  // sessionStorage so an F5 mid-onboarding does not double-count, and
  // gate on ``window.umami`` so a blocked / not-yet-loaded tracker
  // never throws. The user id is intentionally NOT used as the dedup
  // key because we want exactly-once-per-tab semantics; cross-tab
  // counting is done by Umami via the per-session cookieless fingerprint.
  useEffect(() => {
    if (typeof window === "undefined") return;
    const sentKey = "hireex_umami_first_session_sent";
    try {
      if (window.sessionStorage.getItem(sentKey) === "1") return;
    } catch {
      // sessionStorage may throw in iframes / private mode — fall through
      // and just fire the event once per mount.
    }
    const tracker = (window as unknown as { umami?: { track: (n: string) => void } })
      .umami;
    if (!tracker) return;
    tracker.track("app-first-session");
    try {
      window.sessionStorage.setItem(sentKey, "1");
    } catch {
      // Silent — see above.
    }
  }, []);

  // MT-298 + MT-534: persist on every meaningful change. ``firstSavedAt``
  // is preserved across writes so the 24 h TTL is anchored to the first
  // save, not the most recent.
  useEffect(() => {
    if (!sk) return;
    if (phase !== "review" || profile === null) return;
    try {
      const now = Date.now();
      let firstSavedAt = now;
      try {
        const existing = window.localStorage.getItem(sk);
        if (existing) {
          const parsed = JSON.parse(existing) as DraftSnapshot;
          if (typeof parsed.firstSavedAt === "number") {
            firstSavedAt = parsed.firstSavedAt;
          } else if (typeof parsed.savedAt === "number") {
            firstSavedAt = parsed.savedAt;
          }
        }
      } catch {
        /* corrupt prior payload — start the TTL clock at ``now``. */
      }
      const snapshot: DraftSnapshot = {
        profile,
        archetype,
        wizardValue,
        savedAt: now,
        firstSavedAt,
      };
      window.localStorage.setItem(sk, JSON.stringify(snapshot));
    } catch {
      /* localStorage quota / disabled — non-fatal. */
    }
  }, [sk, profile, archetype, wizardValue, phase]);

  // ------------------------------------------------------------------
  // Mutations
  // ------------------------------------------------------------------

  const parseMut = useMutation<
    { profileRes: AutoProfileResponse; archetype: ArchetypeSlug | null },
    unknown,
    File[]
  >({
    mutationFn: async (files) => {
      // MT-98: ``Promise.allSettled`` so a classify-side blip cannot
      // discard an already-good profile parse, and so a profile-side
      // 422 (empty extract) still surfaces as the canonical thrown
      // error the ``onError`` branch uses to mount the paste-text
      // fallback. Classifier failure degrades to ``archetype: null``
      // instead of unwinding the whole flow.
      const [profileSettled, classifySettled] = await Promise.allSettled([
        autoProfile(files),
        classifyArchetype(files),
      ]);
      if (profileSettled.status === "rejected") {
        throw profileSettled.reason;
      }
      const profileRes = profileSettled.value;
      const archetype =
        classifySettled.status === "fulfilled"
          ? classifySettled.value.archetype
          : null;
      return { profileRes, archetype };
    },
    onSuccess: ({ profileRes, archetype: detected }) => {
      setProfile(profileRes.draft_profile);
      setArchetype(detected);
      if (profileRes.warnings.length > 0) {
        toast.warning("Draft ready — with warnings", {
          description: profileRes.warnings.slice(0, 2).join(" - "),
        });
      } else {
        toast.success("Résumé parsed");
      }
      setPhase("review");
      setResumed(false);
    },
    onError: (err) => {
      // MT-296 / MT-531: branch on the server-side ``kind`` enum so
      // LLM-side hiccups (re-running the same bytes won't help) do
      // NOT funnel into the paste-text fallback. Only the truly
      // empty-extraction failure mode mounts the recovery pane; the
      // model-side classes show the raw copy with a one-tap retry.
      const kind = isApiError(err) ? err.kind : null;
      const detail = isApiError(err) ? err.detail : "";
      const PASTE_FALLBACK_KINDS = new Set([
        "extract_empty",
        "extract_unsupported",
        "extract_timeout",
        // MT-537: ``extension_mismatch`` (e.g. Apple Pages PDF with
        // leading BOM bytes, DOCX with .pdf suffix) lands the user
        // on the paste-text fallback rather than a raw toast.
        "extension_mismatch",
      ]);
      // Legacy fallback (pre-MT-531 backends): the kind is unset but
      // the human copy still mentions the empty-extract path. Keep
      // the substring check as a transitional safety net.
      const isExtractFailure =
        (kind && PASTE_FALLBACK_KINDS.has(kind)) ||
        (!kind &&
          /empty after text extraction|empty_extract/i.test(detail));
      if (isExtractFailure) {
        setFailureKind(kind ?? null);
        setPhase("extract_failure");
        return;
      }
      const msg =
        isApiError(err)
          ? err.detail || err.message
          : err instanceof Error
            ? err.message
            : "Parsing failed";
      toast.error(msg);
      setPhase("drop");
    },
  });

  const finalizeMut = useMutation<
    { firstRunId: string },
    unknown,
    {
      profile: CandidateProfile;
      archetype: ArchetypeSlug | null;
      wizard: TwoQuestionWizardValue;
    }
  >({
    mutationFn: async ({ profile: p, archetype: a, wizard }) => {
      const targets =
        wizard.locationScope === "selected_countries"
          ? splitTargets(wizard.locationTargetsRaw)
          : null;
      // MT-975: persist the multi-select on the profile via
      // ``constraints.preferred_work_modes`` so the array preference
      // round-trips. The legacy single ``work_mode`` field on the
      // finalize route stays — derive a non-narrowing representative
      // from the array (singleton → that one, otherwise → "any").
      const profileWithModes: CandidateProfile = {
        ...p,
        constraints: {
          ...(p.constraints ?? {}),
          preferred_work_modes: wizard.workModes,
        },
      };
      const finalized = await finalizeOnboarding({
        profile: profileWithModes,
        location_scope: wizard.locationScope!,
        location_targets: targets,
        work_mode: deriveLegacyWorkMode(wizard.workModes),
      });
      // Persist the archetype slug — independent of finalize so a
      // user editing the inline pill on parsed-review writes through.
      await putOnboarding({ archetype: a });
      return { firstRunId: finalized.first_run_id };
    },
    retry: false,
    onSuccess: ({ firstRunId }) => {
      qc.invalidateQueries({ queryKey: ["settings"] });
      qc.invalidateQueries({ queryKey: ["settings", "profile"] });
      qc.invalidateQueries({ queryKey: ["settings", "personalization"] });
      qc.invalidateQueries({ queryKey: ["onboarding"] });
      // MT-298: clear the draft once finalize succeeded.
      if (sk) {
        try {
          window.localStorage.removeItem(sk);
        } catch {
          /* noop */
        }
      }
      router.push(`/triage?first_run_id=${encodeURIComponent(firstRunId)}`);
    },
    onError: (err) => {
      const msg = isApiError(err)
        ? err.detail || err.message
        : err instanceof Error
          ? err.message
          : "Setup failed";
      toast.error(msg);
      setPhase("review");
    },
  });

  // ------------------------------------------------------------------
  // Phase handlers
  // ------------------------------------------------------------------

  const handleFiles = (files: File[]) => {
    setPhase("parsing");
    parseMut.mutate(files);
  };

  const handleReset = () => {
    setProfile(null);
    setArchetype(null);
    setWizardValue(EMPTY_WIZARD_VALUE);
    setResumed(false);
    if (sk) {
      try {
        window.localStorage.removeItem(sk);
      } catch {
        /* noop */
      }
    }
    setPhase("drop");
  };

  const handleSubmit = () => {
    if (!profile) return;
    setPhase("submitting");
    finalizeMut.mutate({ profile, archetype, wizard: wizardValue });
  };

  // ------------------------------------------------------------------
  // Render
  // ------------------------------------------------------------------

  return (
    <div className="mx-auto flex w-full max-w-2xl flex-col gap-6 py-6">
      {phase === "drop" ? (
        <Dropzone
          onFiles={handleFiles}
          onError={(msg) => toast.error(msg)}
        />
      ) : null}

      {phase === "parsing" ? (
        <section className="grid gap-4">
          <header className="grid gap-1">
            <h1 className="text-2xl font-semibold tracking-tight">
              Reading your résumé…
            </h1>
            <p className="text-sm text-muted-foreground">
              Pulling out skills, work history, and what kind of role
              you&apos;re built for.
            </p>
          </header>
          <ParseStatus running={parseMut.isPending} done={false} />
        </section>
      ) : null}

      {phase === "extract_failure" ? (
        <ExtractFailure
          busy={parseMut.isPending}
          kind={failureKind}
          onPickAnother={() => {
            setPhase("drop");
          }}
          onPasteSubmit={(file) => {
            setPhase("parsing");
            parseMut.mutate([file]);
          }}
          onSkipToManual={() => {
            setProfile({});
            setArchetype(null);
            setWizardValue(EMPTY_WIZARD_VALUE);
            setResumed(false);
            setPhase("review");
          }}
        />
      ) : null}

      {(phase === "review" || phase === "submitting") && profile ? (
        <ParsedReview
          profile={profile}
          setProfile={setProfile}
          archetype={archetype}
          setArchetype={setArchetype}
          wizardValue={wizardValue}
          setWizardValue={setWizardValue}
          onReset={handleReset}
          onSubmit={handleSubmit}
          busy={phase === "submitting" || finalizeMut.isPending}
          resumed={resumed}
        />
      ) : null}

      {phase === "submitting" ? <SubmittingStatus /> : null}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Local ApiError typeguard. We import the type erased — the lib export
// `ApiError` is a class but TypeScript's instanceof narrowing through
// `unknown` requires this small wrapper.
// ---------------------------------------------------------------------------

/** MT-536: elapsed-time strip for the submitting phase.
 *
 *  ``/onboarding/finalize`` waits on a disk write + DB commit + cache
 *  invalidate; the LLM-adjacent ``recompute_user_embedding`` is now
 *  fire-and-forget (post-MT-536) so the wall-clock should land < 2 s.
 *  An elapsed counter mirrors the parse-phase MT-293 strip so a user
 *  who looked away knows the request is still alive instead of refreshing
 *  and triggering the MT-530 race window.
 */
function SubmittingStatus() {
  const [elapsedMs, setElapsedMs] = useState(0);
  useEffect(() => {
    const startedAt = Date.now();
    const id = window.setInterval(() => {
      setElapsedMs(Date.now() - startedAt);
    }, 250);
    return () => window.clearInterval(id);
  }, []);
  const seconds = Math.floor(elapsedMs / 1000);
  return (
    <div
      role="status"
      aria-live="polite"
      className="rounded-lg border border-border bg-muted/30 px-4 py-3 text-sm"
    >
      <p className="font-medium">Looking through jobs…</p>
      <p className="text-xs text-muted-foreground">
        You&apos;ll see the first ones in about a minute.
        {seconds > 2 ? ` (${seconds}s elapsed)` : null}
      </p>
    </div>
  );
}


function isApiError(
  err: unknown,
): err is {
  status: number;
  detail: string;
  message: string;
  kind: string | null;
} {
  return (
    typeof err === "object" &&
    err !== null &&
    "status" in err &&
    "detail" in err &&
    typeof (err as { status: unknown }).status === "number"
  );
}
