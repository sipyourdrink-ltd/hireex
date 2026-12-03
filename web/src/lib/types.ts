/**
 * TypeScript contracts derived strictly from Hireex backend schemas
 * (`api/schemas.py`, `core/profile/schema.py`, `api/routes/discovery.py`,
 * `api/routes/catalog.py`, `api/routes/admin/invitations.py`).
 */

export type UserAction =
  | "applied"
  | "skipped"
  | "next"
  | "interview"
  | "offer"
  | "rejected";

export interface MatchEvidence {
  matched?: string[];
  missing?: string[];
  bonus?: string[];
}

export interface JobRow {
  id: number;
  role_title: string;
  company_title: string;
  role_location: string | null;
  work_type: string | null;
  salary: string | null;
  url: string | null;
  source: string | null;
  posting_date: string | null;
  collection_date: string | null;
  role_description?: string | null;
  match_score: number | null;
  penalty_score: number | null;
  risk_score: number | null;
  friction_score: number | null;
  final_score: number | null;
  freshness_bonus: number | null;
  final_score_adjusted: number | null;
  role_fit: number | null;
  stack_match: number | null;
  ai_depth: number | null;
  salary_potential: number | null;
  growth: number | null;
  reasoning: string | null;
  tailoring_hint: string | null;
  reasoning_summary: string | null;
  match_evidence: MatchEvidence | null;
  dealbreaker_reason:
    | "visa"
    | "location"
    | "comp_floor"
    | "il_only"
    | "other"
    | null;
  user_action: UserAction | null;
  user_action_ts: string | null;
  user_action_reason: string | null;
  is_archived: boolean;
  last_verified_ts: string | null;
  /** Clearly marks built-in demonstration entries. */
  is_sample?: boolean;
}

export interface JobListResponse {
  items: JobRow[];
  total: number;
  cached?: boolean;
  is_sample?: boolean;
}

export interface CandidateProfileData {
  candidateProfile: {
    identity: string;
    summary: string;
    total_years: number;
    target_roles: string[];
  };
  core: { tools: string[] };
  secondary: { tools: string[] };
  exploratory: { tools: string[] };
  constraints: {
    preferred_work_modes: string[];
    reject_phrases: string[];
    geography: {
      preferred: string;
      primary_regions: string[];
      acceptable_with_visa: string[];
    };
    salary: {
      floor: Record<string, number>;
      target_min: Record<string, number>;
      target_max: Record<string, number>;
    };
  };
  hard_no: {
    on_call_24x7: boolean;
    onsite_no_remote_option: boolean;
    defense_classified: boolean;
    security_clearance: boolean;
  };
  preferences: {
    preferred_domains: string[];
    avoid_domains: string[];
  };
}

export interface SourceDescriptor {
  name: string;
  label: string;
  requires_auth: boolean;
  default_on: boolean;
  enabled: boolean;
  homepage_url?: string;
}

export interface SettingsPayload {
  backend: "openrouter" | "ollama" | "local";
  model_default: string;
  model_fallback: string;
  base_url: string;
  prefilter_model: string | null;
  openrouter_api_key: string | null;
  tavily_api_key: string | null;
  source_enabled: Record<string, boolean> | null;
  auto_pipeline: boolean | null;
}

export type AttemptPhase =
  | "queued"
  | "active"
  | "completed"
  | "stopped_by_user"
  | "limit_reached"
  | "failed";

export interface DiscoverySchedule {
  enabled: boolean;
  cadence_minutes: number;
  max_duration_seconds: number;
  max_network_requests: number;
  max_model_tokens: number;
  next_due_at: string | null;
  updated_at: string;
}

export interface DiscoveryAttempt {
  id: string;
  user_id: string;
  user_email: string | null;
  trigger_kind: "manual" | "scheduled" | "triage_refresh" | "admin_collect";
  phase: AttemptPhase;
  outcome_reason: string | null;
  limit_hit: "time" | "network" | "tokens" | null;
  stop_requested_at: string | null;
  stop_requested_by: string | null;
  stop_actor_role: "user" | "admin" | null;
  queued_at: string;
  started_at: string | null;
  finished_at: string | null;
  sources_checked: number;
  postings_found: number;
  postings_new: number;
  limits: {
    max_duration_seconds: number;
    max_network_requests: number;
    max_model_tokens: number;
  };
  usage: {
    elapsed_seconds: number;
    network_requests_used: number;
    model_tokens_used: number;
  };
}

export interface DiscoveryStatus {
  is_working: boolean;
  working_since: string | null;
  current_attempt: DiscoveryAttempt | null;
  last_finished_at: string | null;
  last_outcome: AttemptPhase | null;
  last_outcome_reason: string | null;
  last_limit_hit: "time" | "network" | "tokens" | null;
  last_attempt_id: string | null;
  schedule: DiscoverySchedule;
  is_sample?: boolean;
}

export interface DiscoveryAttemptList {
  items: DiscoveryAttempt[];
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
  is_sample?: boolean;
}

export interface DiscoveryAttemptEvent {
  seq: number;
  occurred_at: string;
  severity: "info" | "warning" | "error";
  message: string;
}

export interface AdminDiscoveryOverview {
  healthy: boolean;
  summary: string;
  active_attempts: number;
  last_completed_at: string | null;
  last_failure_at: string | null;
  last_failure_reason: string | null;
  logs_hint: string;
  is_sample?: boolean;
}

export interface InvitationRow {
  id: string;
  email: string;
  status: string;
  created_at: string;
}

export type LlmMode = "local" | "own_key" | "none";

export interface LocalModelItem {
  name: string;
  size_label?: string;
}

export interface LocalModelConfig {
  enabled: boolean;
  base_url: string;
  model: string;
}

export interface LocalModelStatus {
  mode: LlmMode;
  available: boolean;
  base_url: string | null;
  model: string | null;
  reachable: boolean | null;
  message: string;
}

export interface LlmSettings {
  mode: LlmMode;
  local: {
    base_url: string;
    model: string | null;
  };
  own_key: {
    key_set: boolean;
  };
}

export interface LlmSettingsUpdate {
  mode: LlmMode;
  local: {
    base_url: string;
    model: string | null;
  };
  own_key: {
    key_set: boolean;
    /** Write-only API key; never returned by GET /settings/llm or stored locally. */
    api_key?: string;
  };
}

export interface LocalModelConnectionResult {
  ok: boolean;
  message: string;
  models: LocalModelItem[];
  latency_ms?: number;
  error_code?: string;
  status?: number;
}

export type EmailFrequency = "never" | "daily" | "weekly";

export interface AlertPreferences {
  enabled: boolean;
  topic_good_postings: boolean;
  topic_discovery_issue: boolean;
  topic_tracked_closed: boolean;
  email_frequency: EmailFrequency;
  quiet_start_hour: number;
  quiet_end_hour: number;
  timezone: string;
  mail_configured_by_operator: boolean;
  updated_at: string;
  is_sample?: boolean;
}

export interface AlertEntry {
  id: string;
  kind: "good_postings_summary" | "discovery_issue" | "tracked_closed";
  title: string;
  body: string;
  target_path: string;
  done_at: string | null;
  created_at: string;
}

export interface AlertList {
  items: AlertEntry[];
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
  is_sample?: boolean;
}

export interface OperatorMailHealth {
  configured: boolean;
  working: boolean;
  summary: string;
  last_attempt_at: string | null;
  logs_hint: string;
  is_sample?: boolean;
}

export interface PostingFieldsPayload {
  posting_id: number;
  status: "pending" | "structured" | "unprocessed_limit" | "no_model" | "failed";
  status_message: string | null;
  fields: Record<string, string | number | string[] | null>;
  evidence: Record<string, string>;
  user_overridden_fields: string[];
  model_used: string | null;
  tokens_used: number;
  processed_at: string | null;
  is_sample?: boolean;
}
