# Search and application review on small screens

On 10 December 2026 the static web export passed all 12 combinations below in headless Chromium 158. Each case used a synthetic account, a queued search with automatic execution off, an older 97-point posting, and an unverified work sample marked for review. All API boundaries were local fixtures. The browser recorded zero HTTP mutations and downloaded an export with the exact fixture values.

| Browser geometry | Input | English | Russian | Hebrew |
| --- | --- | --- | --- | --- |
| 320 × 690 CSS px | Emulated touch | Pass | Pass | Pass |
| 390 × 844 CSS px | Emulated touch | Pass | Pass | Pass |
| 640 × 900 output at 200% zoom-equivalent reflow, 320 × 450 CSS px | Keyboard | Pass | Pass | Pass |
| 1280 × 900 CSS px | Keyboard | Pass | Pass | Pass |

In all six desktop and reflow cases the keyboard test starts with Tab. Enter on the skip link moves focus to the main content. Tab reaches the primary action, Mark done and the optional longer review in that order. Two Shift+Tab presses return to the primary action. Enter opens the selected search. Later drawer checks focus controls individually before testing activation and focus recovery.

Each case exercised these five surfaces.

- **Today.** A person returning after 15 days saw the latest run state, the five-minute action and an optional 15-minute review. A reviewed reply took priority after the user explicitly kept it. Marking the action done survived reloading. The device stored elapsed time and the posting ID. It did not store the pasted message.
- **Search.** The primary action opened its exact run. A queued run with automatic execution off displayed that state, with no older job promoted into its results. The budget rings fit the available width.
- **Decision and evidence.** A blocking residency requirement appeared beside a score of 97. A changed source was marked for review. Opening the editor focused its source field. Cancel restored focus to Edit. The mixed-language title and company survived copying.
- **Reply review.** A pasted interview invitation mixed Hebrew, Russian, an English email address and a date. All original text remained available while reviewing the suggested status. Escape closed the drawer and returned focus to the selected job.
- **Export.** The browser downloaded JSON and compared the decoded payload with the full fixture, including the original names, dates, Hebrew and Cyrillic excerpts, salary units and email. Every surface was checked for horizontal page overflow. The primary touch action measured at least 44 CSS pixels high on both phone sizes.

Run `pnpm build:static` in `web`, then `pnpm exec playwright test e2e/review-matrix.spec.ts`. The runner attaches one requirement-evidence screenshot per case. The browser accessibility tree supplies accessible roles and names for interaction. The keyboard cases activate focused controls using Enter and check focus restoration after closing an editor or drawer.

**Manual checks pending.** Hardware touch, native browser zoom controls, VoiceOver and TalkBack require physical-device or assistive-technology sessions. The automated reflow case uses a 320 × 450 CSS viewport and device scale factor two, producing 640 × 900 screenshots.
