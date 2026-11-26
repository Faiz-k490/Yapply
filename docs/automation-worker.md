# Application automation worker

For the new owned-session synthetic executor, see [V2 execution service](execution-v2.md). It proves packet approval, multi-page filling, server confirmation, and interrupted-submission recovery on a fictional local portal. The single-page worker described below remains unchanged.

For bound workspaces, pass `--command-id` and `--worker-thread` to mutating CLIs. The shared gate checks ownership and pause before every Python field action. Use [native chat coordination](dots-adapter.md) for end-to-end supervision. The limitations below describe this optional single-page helper, not the supervising browser agent.

Implementation started October 16, 2026. This is the automation pivot: a separate async executor performs repetitive browser operations and returns a compact report to the supervising agent. The current backend is local Playwright. There are no model calls inside the worker and no hosted-provider credentials to configure.

## Backend decision

| Option | Verified capability | Decision for this prototype |
| --- | --- | --- |
| Dots | Its cloud computer can run software, and local skills work with a connected computer. | [Local skill adapter](dots-adapter.md) implemented with asynchronous start/status receipts. Account connection remains unverified; this is not a direct Dots API client. |
| Muse | The personal agent has a dedicated computer and browser. Meta also offers model APIs. | A model API alone does not establish programmatic control of a user's Muse browser. No compatible connection was verified here. |
| Grok Bot | Official docs describe its app and persistent computer workflow. | No programmatic dispatch connection was verified here. |
| Async Playwright script | Installed Playwright 1.58.0 exposes persistent Chrome profiles, exact label locators, uploads and readback. | Implemented optional local backend, without model calls for routine filling. |

Sources checked October 16: [Dots](https://learn.chatgpt.com/docs/dots), [Muse](https://about.fb.com/news/2026/09/introducing-muse-personal-ai-agent/), [Grok Bot](https://docs.x.ai/grok-bot/get-started), [Playwright actions](https://playwright.dev/python/docs/input), [persistent browser contexts](https://playwright.dev/python/docs/api/class-browsertype#browser-type-launch-persistent-context).

The execution interface (`open`, `inspect`, `apply`, `verify`, `close`) separates browser control from job persistence. The Dots adapter supervises that local worker through the documented connected-computer skill path. A future hosted browser backend must prove it supports the driver contract before it is selectable.

## Local setup and test

The optional worker needs Playwright and installed Chrome. It uses a dedicated browser profile under `.yapply/execution/browser-profile`, not your everyday Chrome profile. This does not automatically inherit logins or the Simplify extension. The core CLI still has only its original ReportLab dependency.

For a Python environment without Playwright, install the optional requirements deliberately:

```bash
python3 -m pip install -r requirements-worker.txt
```

Playwright is used because Python's standard library cannot provide modern browser DOM interaction, file uploads, or browser lifecycle management. It is isolated from core runtime requirements. No package was installed on the development machine for this prototype.

Create the synthetic fixture in a **new** directory. It includes a real fictional PDF, six mapped fields, and one deliberately unanswered start-date question:

```bash
python3 scripts/application_worker.py --root /tmp/yapply-worker-demo demo
python3 scripts/application_worker.py --root /tmp/yapply-worker-demo run worker-demo --headed --review-seconds 0
python3 scripts/application_worker.py --root /tmp/yapply-worker-demo status worker-demo
```

Expected result: six verified fields, `needs_input` for `Available from`, and no submission. The report returns immediately after filling and screenshot capture. Nonzero review seconds are opt-in and delay completion while holding Chrome open. Add the verified test answer to the generated `demo-plan.json`, enqueue with `--replace`, and rerun to reach `ready_for_review`. On resume, inputs are rechecked and refilled if the browser lost them.

## Real application handoff

Initialize the ordinary Yapply workspace first. Inspect the actual form, using its final application URL:

```bash
python3 scripts/application_worker.py --root /path/to/workspace inspect https://employer.example/apply/123
```

Create a private JSON plan using labels and control types from that inspection:

```json
{
  "schema_version": 1,
  "slug": "example-intern",
  "url": "https://employer.example/apply/123",
  "fields": [
    {"label": "Full name", "kind": "text", "value": "Jordan Lee", "source": "profile.identity.name"},
    {"label": "Work preference", "kind": "select", "value": "Remote", "source": "user-confirmed preference"},
    {"label": "Resume", "kind": "file", "path": "../applications/example-intern/output/resume.pdf", "source": "validated application resume"}
  ]
}
```

Attachment paths resolve relative to the plan file. Enqueue pins each file's SHA-256. Source references are required but are reviewed by the supervising agent, not semantically validated by this worker. A nonempty source string is not proof that an answer is true.

```bash
python3 scripts/application_worker.py --root /path/to/workspace enqueue /path/to/plan.json
python3 scripts/application_worker.py --root /path/to/workspace run example-intern --headed --review-seconds 0
```

Filling and uploading can transmit information immediately. Run only after the user has authorized the data and destination. No real applicant data is included in fixtures or tests.

## Persistence and limits

SQLite transactions store plans, compact reports and append-only execution events. A process lock prevents simultaneous writers and browser-profile contention; the kernel releases it if the process dies. macOS and Linux are currently supported. Status reads do not take the writer lock. Identical imports are idempotent; plan revisions require explicit replacement. Answer values live in the private plan, not event reports. Attachment hashes are local only.

Each run is bounded to 180 seconds plus an optional review window of up to 300 seconds. Cancellation saves an interrupted checkpoint. An ungraceful termination may leave `filling` as the last observed state; it does not prove a worker remains active. Rerunning acquires the lock, reloads the plan and verifies all mapped values against the actual form. Browser errors are reported by type without logging their potentially private contents.

Native text, select, checkbox and file inputs with unique labels are supported. Changed URLs, missing or ambiguous fields, unknown required answers, password fields, embedded frames, and unsupported widgets need inspection or an adapter. Multi-page navigation, custom ATS widgets, login flows, CAPTCHA, Simplify invocation and submission are not implemented. `ready_for_review` only describes the current single page. It does not mark either tracker applied.

Review screenshots, browser storage, and queued answers are private data under `.yapply/execution`. The browser can send mapped answers and attachments to the selected site even before a submit action. The worker does not send telemetry or run a background service. Async code is not a promise of unattended operation after its process exits.

## Verification and remaining gate

The unit suite exercises interruption/resume, actual-value rechecks, changed documents, ambiguous controls, option matching, final revalidation, idempotent imports, locking, failure reporting and unchanged trackers. Tests use a deterministic browser double; this does not establish real-browser or ATS compatibility.

The real Chrome test is opt-in:

```bash
YAPPLY_BROWSER_TESTS=1 python3 -m unittest discover -s tests -p test_application_worker.py -v
```

It fills six fields and uploads a PDF, verifies no submission, supplies the missing answer, and checks a resumed run reaches seven verified fields. In this development session, Chrome startup failed with `TargetClosedError` / SIGABRT under the restricted shell, and the available computer-use tool reported Chrome unavailable. That restriction still applies to this coding session. A subsequent connected-computer run succeeded: `f16b3827-96bc-4881-a2b1-501990ad41f0` verified six fields and the PDF upload, then returned needs_input for the intentionally missing date. Its saved screenshot also shows Not submitted. See [the pilot evidence](dots-adapter.md#successful-connected-computer-pilot). The subsequent run `6e2b0bf7-eaed-4b2d-aeba-6a7a24a45e74` supplied the synthetic date and verified all seven fields with ready_for_review. A real ATS pilot and measurement of total token savings remain pending.
