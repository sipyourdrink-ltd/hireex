# What the score means

Hireex scores jobs against **your saved profile** to help you decide what to
review first. Current manual and automatic matching use **formula version 2**.
A stored version-1 score keeps its original meaning; upgrading Hireex or opening
a job does not recalculate it.

A score is not an offer probability, proof that an employer will respond, or an
assessment of a person's worth, health or psychological traits. The model
estimates the inputs; Hireex applies the arithmetic below. Check the explanation
and the original posting before acting on the result.

The implementation contracts are [v2 arithmetic](../domain/scoring_v2.py),
[model output and legacy arithmetic](../domain/scoring.py),
[verified criteria](../domain/scoring_context.py), and
[version selection and persistence](../app/services/scoring.py).

## Current formula: match, five axes, discounts and age

The model must supply all nine assessment values:

| Input | Range | Meaning in the assessment |
|---|---:|---|
| `match_score` | 0–100 | Overall match to the job's requirements |
| `role_fit` | 0–10 | Fit of the role to the saved profile |
| `stack_match` | 0–10 | Match of the technical stack |
| `ai_depth` | 0–10 | Depth of the role's AI work |
| `salary_potential` | 0–10 | Salary potential supported by the available information |
| `growth` | 0–10 | Growth potential |
| `penalty` | 0–100 | Severity of missing hard requirements |
| `risk` | 0–100 | Uncertainty or mismatch risk |
| `friction` | 0–100 | Application or process friction |

### 1. Positive base

Overall match contributes **55%**. The five axes together contribute **45%**,
equally weighted: each can contribute up to 9 points to the 100-point base.

```text
axis_sum = role_fit + stack_match + ai_depth + salary_potential + growth
positive_base = 100 × (0.55 × match_score / 100 + 0.45 × axis_sum / 50)
```

### 2. Negative factors

Penalty, risk and friction reduce the base through one multiplier:

```text
haircut_multiplier = 1 − 0.25 × penalty / 100
                       − 0.15 × risk / 100
                       − 0.10 × friction / 100
```

The multiplier ranges from 1 when all three inputs are zero to 0.5 when all
three are 100. These are proportional reductions of the base, not points
subtracted from the final score. The model is instructed to distinguish
confirmed conflicts from uncertainty and process friction, and to avoid
counting one problem twice.

### 3. Age

Age is measured at evaluation time, using the posting date when available and
the collection date otherwise. It includes fractions of a day.

```text
age_multiplier = 1                                  if age_in_days ≤ 7
age_multiplier = max(0.5, 1 − (age_in_days − 7) / 30) otherwise

final_score = positive_base × haircut_multiplier × age_multiplier
```

The first seven days receive no age discount. The multiplier then falls
linearly and reaches its **0.5 floor at day 22**. Later dates keep that floor;
future-dated postings receive multiplier 1. The floor applies to the age
multiplier, not to the final score.

The base, both multipliers and final score are rounded to four decimal places
at their respective calculation steps. All v2 inputs must be finite numbers
within their stated ranges. Missing values, booleans, numeric strings and
out-of-range values are rejected; they are not clamped or filled with defaults.

## Worked example

Suppose `match_score` is 80, all five axes are 8, `penalty` is 20, `risk` is 20,
and `friction` is 10:

```text
positive_base = 100 × (0.55 × 80 / 100 + 0.45 × 40 / 50) = 80
haircut_multiplier = 1 − 0.25 × 0.20 − 0.15 × 0.20 − 0.10 × 0.10 = 0.91
```

| Age at evaluation | Age multiplier | Final calculation | Score | Tier | Recommendation |
|---|---:|---|---:|---|---|
| Through day 7 | 1 | 80 × 0.91 × 1 | 72.8 | B | Apply |
| Day 13 | 0.8 | 80 × 0.91 × 0.8 | 58.24 | D | Consider |
| Day 22 and later | 0.5 | 80 × 0.91 × 0.5 | 36.4 | F | Skip |

These are separate evaluations with the same assessment at different ages,
not automatic daily updates to one saved result. A 58.24 score does not mean a
58.24% chance of an interview or offer.

Tier and recommendation both use the **final score**:

| Final score | Tier | Recommendation |
|---|---|---|
| 90–100 | S | Apply |
| 80 to below 90 | A | Apply |
| 70 to below 80 | B | Apply |
| 60 to below 70 | C | Consider |
| 50 to below 60 | D | Consider |
| Below 50 | F | Skip |

## Requirements, preferences and unknown information

The explanation distinguishes hard requirements from preferences. A criterion
can be supported (`met: true`), contradicted (`met: false`), or unknown
(`met: null`). An omitted qualification or unpublished term is not proof of a
failed requirement. Work and interview conditions should be assessed against
preferences you actually saved, without inferring personal or health traits.

Hireex also makes two deterministic comparisons when the relevant profile
fields are present:

- **Published salary floor — requirement.** A published maximum below your
  saved minimum fails the check; a published minimum at or above it passes.
  A range that straddles your minimum remains unknown. Missing amounts,
  incomparable currencies or pay periods also remain unknown. Monthly and
  yearly figures can be converted between those two periods; hourly pay is
  not converted into a salary without a work schedule. No currency exchange
  rate is assumed.
- **Listed work-mode preference — preference.** A stated work mode is compared
  with your saved allowed modes. A different mode is a preference mismatch;
  an unstated mode is unknown. This check does not turn a preference into a
  missing hard requirement.

These verified terms take precedence over a conflicting model criterion with
the same name. The missing-requirements list includes a verified term only when
it is a requirement with a confirmed failure. Here, *verified* means checked
against the supplied structured fields, not independently certified by the
employer.

The model still supplies the numeric assessment. Unknown information has no
fixed numeric deduction, automatic weight redistribution or calibrated
uncertainty interval in this formula. In particular, an unpublished salary
does not establish that the role meets your salary floor.

## Read the stored explanation

A saved evaluation records its provider/model, profile version, formula
version, evidence, criteria, missing requirements, reasoning and evaluation
time. Version 2 also records the assessment and both multipliers, tier and
recommendation. `model_fit` and persisted `raw_score` represent the **positive
base**; the final `score` includes the discounts. The model response still
includes the four legacy dimensions for compatibility; they do not calculate
the v2 base.

Evidence quotes must appear exactly in their named source: the posting text
with its supplied structured terms, or the serialized saved profile. Invalid
output is rejected. Quote validation checks that the text exists; it cannot
prove the posting is accurate or that the model's interpretation is correct.

Check location, work authorization, salary and required skills in the original
posting. Two models can assign different inputs to the same evidence; a changed
profile can also change the result. Collection time is a weaker recency signal
than an actual publication date.

## Versions, caching and recalculation

The current single-job and batch HTTP matching routes and the automatic matcher
explicitly select v2. Internal scoring callers still have an explicit version
parameter whose compatibility default is v1. Merely receiving an assessment
in model output does not change the version requested by that caller. A v2
request requires a complete valid assessment; it cannot fall back to v1.

Hireex reuses a stored result when the saved profile version, posting content,
provider/model configuration and formula version match. Time passing is not a
cache invalidation: opening a page or repeating an unchanged matching request
does not by itself refresh the age discount. Changing relevant inputs makes a
new evaluation possible; a new provider call may have a cost.

Existing v1 rows are read as v1, without invented v2 assessment values, tiers or
multipliers. An explicit current matching request for such a job requests v2
and cannot reuse its v1 cache entry. Background matching of unscored jobs does
not silently replace existing v1 scores. An application upgrade alone does not
rescore saved jobs.

### Legacy v1, retained for existing scores

Version 1 combines four 0–10 dimensions and a separate freshness contribution:

```text
fit = 10 × (0.35 × skills + 0.25 × seniority
            + 0.20 × location + 0.20 × compensation)
freshness = 100 × max(0, 1 − max(0, age_in_days) / 30)
score = 0.80 × fit + 0.20 × freshness
```

Legacy dimensions are clamped to 0–10 and the combined inputs to 0–100. Its
freshness reaches zero at day 30. This **80/20 formula belongs to v1**; it is not
the current v2 calculation or a way to reconstruct v2 from a legacy result.

Future formula changes must retain explicit versions, numerical and
missing-data tests, and a stated migration/recomputation policy. Stored scores
must keep their original interpretation until a new evaluation replaces them.
