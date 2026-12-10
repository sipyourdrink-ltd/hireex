# One question from a job review

Open [index.html](index.html) in a browser from a local checkout or save the
raw HTML first. No install, account, API key, dependency or network is needed
to see the question. Choose English, Russian or Hebrew, then pick the one
detail that could change your decision.

Use the question as written, or review the optional prompt. Choose **Copy
draft** only if you want to use another app. Paste it yourself into
[Claude Duet](https://support.claude.com/en/articles/17631495-get-started-with-claude-duet)
or another assistant. If copying is unavailable, the text is selected so you
can use your device's copy command. Clearing removes the current selection
from the page. It cannot undo an earlier clipboard write, sync or paste.

## Boundaries

- This is a manual text handoff. Duet runs in the cloud, requires an eligible
  plan and has its own data handling and tool permissions. A prompt asking for
  a draft only cannot enforce another app's behavior. No account is connected
  here. There is no deep link, background task, phone pairing or messaging API.
- The optional file picker reads one local JSON file up to 65,536 bytes.
  Use the *result object* from a compatible `find_jobs_to_review` client
  (structuredContent or decoded content text), without an MCP envelope.
  There is no requirement to export data to use the manual choices. Avoid
  saving personal files on a shared device. No text from an imported record
  is rendered or copied. Only fixed question and work-mode categories are
  used to choose a template. Card numbers correspond to the source order.
- The reader checks just the fields used for selection. This is neither a
  vacancy validator nor a claim that the data is current. The prompt may
  reveal a topic, such as interest in remote work. Verify every answer.
  The page makes no requests, stores no history and never sends a message.

## Minimal example

Save this as a local JSON file, then open the file from the page.

```json
{"schema_version":1,"scope":"stored_open_jobs","items":[
  {"needs_check":"verify_location","work_type":"remote"},
  {"needs_check":"verify_pay","work_type":"hybrid"}
]}
```

The page accepts one to three cards. Allowed checks are verify_location,
verify_pay, verify_work_type and review_posting. A work_type must be remote,
hybrid, onsite or null. Unknown inputs clear the previous draft.

## Reproduce the offline checks

With Python, Playwright and Chromium installed in a test environment, run
`python tools/duet/browser_check.py`. Set CHROMIUM to the browser executable
when needed. The harness uses synthetic data, blocks remote loads and mocks
the clipboard. It verifies browser behavior only. No assistant is invoked.
