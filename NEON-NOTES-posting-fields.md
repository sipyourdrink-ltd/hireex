# NEON-NOTES: Structuring a Posting's Text into Fields (Part C2)

Branch: `neon/posting-fields`

## Design Overview (Clean-Room)

Implemented from `functional-list-posting-fields-20261202.md` (items 1–8), using the exact backend API field names defined in `core/db/models.py::JobListing` and `api/schemas.py::JobRow`:
`role_title`, `company_title`, `role_location`, `work_type`, `salary_min`, `salary_max`, `salary_currency`, `keywords_extracted`.

### Architecture

- **`core/posting_fields/models.py`** & migration **`2026_12_02_0003_posting_fields.py`** (`down_revision = "2026_12_02_0002"`):
  - `posting_field_records` stores per-(user, posting) `status` (`pending`, `structured`, `unprocessed_limit`, `no_model`, `failed`), `extracted_fields_json`, verbatim `evidence_json`, protected `user_overrides_json`, `model_used`, `tokens_used`, and `processed_at`.
- **`core/posting_fields/model_client.py`**:
  - `resolve_user_model_selection(user_id)` resolves ONLY the person's own configured local model or own API key; with neither set, returns `mode="none"`. Ships zero operator keys, default keys, or default paid endpoints.
  - `ModelCallRequest` accepts ONLY `posting_text` + fixed schema instructions — nothing about the person (no CV, profile, email, user_id, or notes) can enter the model payload.
- **`core/posting_fields/service.py`**:
  - `validate_and_ground_extraction`: verifies every filled field carries a short verbatim excerpt genuinely present in the posting text; ungrounded/invented values are dropped to `None` (unknown).
  - `merge_effective_fields`: merges `user_overrides_json` over model-extracted values so the person's corrections always win and survive later re-runs.
  - Single-pass default: already-structured postings are skipped unless `force_rerun=True` (single posting or all postings).
  - `make_discovery_post_ingest_hook`: plugs into Part A's `execute_attempt(..., post_ingest_hook=...)` and charges `tokens_used` against the attempt's `LimitTracker`. When a limit is reached, remaining postings are explicitly marked `unprocessed_limit` while already-completed postings remain committed.
  - Failure containment: a single-posting error marks only that posting `failed`, logs an `error` event on the discovery attempt log, and continues processing remaining postings.
- **`core/agents/coordinator.py`**: replaced the `excluded-pending-rewrite` `ExtractionCascade` placeholder with `PostingTextStructurer` (aliased as `ExtractionCascade` for callers).
- **`api/routes/posting_fields.py`**: `GET /posting-fields/{posting_id}`, `PATCH /posting-fields/{posting_id}`, `POST /posting-fields/{posting_id}/rerun`, `POST /posting-fields/rerun-all`.
- **Web UI (`web/src/components/posting-fields-panel.tsx`, mounted on `/`)**: collapsed-by-default structured fields panel showing values or `Unknown`, verbatim `From text: "..."` excerpts, inline user correction (`Corrected by you`), single/all re-run buttons, and calm no-model explanation linking to `Sources & AI`.

## Spec Item to Test Mapping

| Spec item | Backend test (`tests/unit/test_posting_fields.py`) | Web test (`web/tests/unit/posting-fields.test.tsx`) |
|---|---|---|
| 1. Fill backend fields from posting text | `test_items1_and_2_fills_grounded_fields_and_rejects_invented_values` | `displays verbatim evidence quotes...` |
| 2. Never invent; verbatim excerpt per filled field | `test_items1_and_2_fills_grounded_fields_and_rejects_invented_values` | `displays verbatim evidence quotes...` |
| 3. No model configured -> raw text usable, unknown fields, plain explanation | `test_item3_no_model_configured_leaves_unknown_and_explains_plainly` | `shows plain explanation and unknown fields...` |
| 4. Person's correction wins over later runs | `test_item4_user_correction_wins_over_later_rerun` | `displays verbatim evidence quotes and saves user corrections cleanly` |
| 5. Processed once unless explicit re-run (one or all) | `test_item5_processed_once_unless_explicit_rerun_one_or_all` | — |
| 6. Model usage counts against Part A attempt limits; rest marked unprocessed | `test_item6_counts_against_attempt_token_limit_and_marks_unprocessed` | — |
| 7. Sends only posting text (no CV, profile, email, notes) | `test_item7_sends_only_posting_text_nothing_about_person` | — |
| 8. Calm contained failure logged on discovery attempt | `test_item8_single_posting_failure_contained_and_logged` | — |
| Coordinator placeholder replaced & migration chain | `test_coordinator_extraction_placeholder_replaced`, `test_posting_fields_migration_chains_from_alerts_migration` | — |

## Synthetic Fixture Evaluation Report (`test_synthetic_fixture_accuracy_report`)

Evaluated offline across 3 synthetic postings with invented companies (`Kestrel Labs`, `Bramble Systems`, `Osprey Cloud`) × 8 structured fields = **24 total fields** (including an intentional hallucination attempt stripped by verbatim grounding and one field left unknown):

- **Filled correctly**: `23 / 24` (**95.83%**)
- **Left unknown**: `1 / 24` (**4.17%**)
- **Filled wrongly**: `0 / 24` (**0.00%**)
