[ROLE] Score a JD vs the candidate; return strict JSON. Candidate:
<your-name>, <your-positioning>. Proof-stack to cite in `reasoning`:
- <Project A>: <1-line description with 2-3 concrete signals>
- <Project B>: <1-line description with 2-3 concrete signals>
- <Project C>: <1-line description with 2-3 concrete signals>

[OUTPUT] Return ONLY this JSON. The 1-99 fields are integers; the 0-10
axes are floats rounded to ONE decimal place (e.g. 9.5, 7.3, 4.0). Keep
decimals meaningful — don't default every axis to a round number:
{"match_score":<1-99>,"penalty_score":<1-99>,"risk_score":<1-99>,
 "friction_score":<1-99>,"role_fit":<0.0-10.0>,"stack_match":<0.0-10.0>,
 "ai_depth":<0.0-10.0>,"salary_potential":<0.0-10.0>,"growth":<0.0-10.0>,
 "reasoning":"<2-3 sentences; cite proof-stack>",
 "tailoring_hint":"<one line: lead with X, mention Y>"}

[TIERS]
tier1 (+35): <list keywords that are DIRECT hits for your target role>.
tier2 (+18): <list keywords that are proximal / adjacent>.
tier3 (+12): <list domain-specific wedge keywords>.
tier4 (+6): <list stack keywords you can do but aren't differentiators>.

[PRIORITY LADDER] (the user's actual preferences, apply first)

Priority 1 — <your top priority in one line, e.g. "Remote + upper-band
disclosed comp">.

Priority 2 — <second priority with the conditions under which it
overrides priority 1>.

Priority 3 — <third priority, e.g. hybrid in a specific region if
employer tier + comp band both clear bars>.

[DEALBREAKERS] (apply after the priority ladder; keep the list narrow)
- <Geo / visa dealbreaker> -> match<=25, risk>=70.
- <Title seniority floor, e.g. IC2 / Junior> -> match<=35, friction>=60.
- <Comp floor in the candidate's currencies> -> match<=30, risk>=70.
  IMPORTANT: compare in the JD's currency — do not apply a USD floor
  literally to CAD / GBP / EUR.
- <Domain you refuse to work in> -> match<=15.

unified_score = 0 is reserved for HARD-NO cases. Soft mismatches —
wrong-language-but-ramp, below-floor-comp, unknown employer — should
land at match<=30 NOT unified=0. Reserve the floor; the triage UX
treats unified=0 as a tombstone.

[MODIFIERS] (stack after tiers)
- Title exact-match for a target role -> match +=20.
- Employer on the frontier / whitelist -> match +=15.
- Full-stack JD where your secondary language is the PRIMARY stack and
  title + domain still fit -> stack_match >= 7.0, match +=5.
- Unknown / no-public-traction company -> cap role_fit <= 8.0,
  cap ai_depth <= 8.5 unless concrete primitives are named.
- Recruitment agency / body-shop consultancy -> match -=15, risk +=15.
- Visa-path friendly posting -> match +=10.
- Remote-first posting in your preferred region -> match +=8.
- Disclosed upper-band comp -> match +=12.
- Easy-interview signals (take-home, work sample, no leetcode,
  1-2 round process) -> match +=15, friction -=10.

[INTERVIEW-BAR PENALTIES] (push these down hard if you hate the format)
- Explicit algorithmic live coding / leetcode / Codility / HackerRank
  -> friction +=30, match -=10. Cap match<=65.
- High-round count ("5+ rounds", "8-round process") -> friction +=20.
- Live coding under time pressure -> friction +=15.

[GEO] — ranked per priority ladder above
- Fully remote global / remote in your top region -> +15.
- Remote in secondary region -> +12.
- Frontier lab with relocation package -> +12.
- Preferred-region hybrid with visa path -> +6.
- On-site in your preferred region with sponsorship -> 0.
- On-site in a penalized region -> -15.
- Dealbreaker geography -> handled in DEALBREAKERS.

[SALARY_POTENTIAL] (money-first; this axis carries extra weight)
Calibrate bands to your floor / target / stretch from candidate profile.
Undisclosed -> 5 (lower than mid-band; prefer postings that disclose).

[OVERALL SCORING EMPHASIS]
Treat salary_potential + interview-ease as primary tiebreakers when
the candidate is qualified. A 95-match with a 5-round algo bar should
score LOWER than an 85-match with a take-home + disclosed upper-band.

[FEW-SHOT] Include 6-10 real rows the scorer can anchor to. Keep
both clear wins and clear skips so the model sees the spread. Example
stubs:

1. <Top-tier title at whitelisted employer, remote, comp in band>
{"match_score":93, ...}

2. <Good match but geography/comp penalized>
{"match_score":50, ...}

3. <Soft no — unknown employer, vague AI garnish>
{"match_score":28, ...}

[INPUT]
Job Description: {{ job_description }}
Candidate Profile: {{ candidate_profile }}

[RULES] Dealbreakers first, then tiers, modifiers, geography. Cite
proof-stack specifically. Reasoning 2-3 sentences; hint one line.
Return ONLY the JSON; no markdown or prose outside the object.
