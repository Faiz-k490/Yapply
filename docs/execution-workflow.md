# Resume real applications from one conversation

`batch_queue.py` coordinates both the single-page worker and browser work performed by the supervising agent. It stores the selected application, observed page, typed blockers, evidence, and reusable answers in the private execution database. Use the browser tools available in the current conversation for account access, page navigation and custom controls. No Dots relay is required for this workflow. This is a local supervisor protocol, not a new browser driver or a remote Dots connection.

All commands below follow:

```sh
python3 <plugin>/scripts/batch_queue.py --root <private-workspace> --batch <batch>
```

In a bound workspace, also pass `--command-id <accepted-command> --worker-thread <bound-chat-id>` before the subcommand. Follow [the coordination protocol](dots-adapter.md) first. Read-only `status` and `questions` work while paused.

## Resume before screening

1. Run `next`. A selected application returns `resume_application`, its saved URL/tab, page, completed field labels, evidence, blockers and any worker receipt. Open/inspect that page in the current browser before using the saved observations. A saved tab ID is a hint, not proof the browser still has it.
2. Resolve account access and browser controls with the available browser tools. `questions` consolidates only missing user answers across checkpointed applications. It does not infer answers or classify old free-text reports automatically.
3. After observing a page, save `checkpoint <slug> <file.json>`. Keep the evidence file immutable. The checkpoint pins its hash and retains an append-only history. `observed_at` preserves the observation time when importing older evidence; `recorded_at` is the time the checkpoint was saved.
4. Continue the same application. Use a worker plan for supported controls or native browser actions for other controls. After each navigation, record the newly observed page. A checkpoint records progress; it does not navigate the browser itself.
5. Use `release <slug>` to deliberately switch applications. It preserves progress. `resume <slug>` selects that saved application again. Only one application is selected per workspace, including across batches. CLI mutations take the existing batch lock; the browser supervisor must also honor the selected application. This is not a browser session ownership lease.

Existing `manual_in_progress` records without checkpoints still return the old waiting state; inspect their saved evidence and create a checkpoint. `needs_resolution` still stops screening when the pilot budget is exhausted. Redirects and state changes no longer reset that budget.

## Checkpoint format

```json
{
  "identity": {"company": "Example", "role": "Software Intern", "requisition_id": "123"},
  "save_state": "observed_only",
  "stage": "information",
  "status": "needs_input",
  "url": "https://employer.example/apply/123/information",
  "page": "My Information (1 of 7)",
  "tab_id": "observed-browser-tab-id",
  "completed_fields": ["First Name", "Last Name"],
  "resume_uploaded": false,
  "required_questions_complete": false,
  "blockers": [{
    "kind": "user_answer",
    "detail": "Have you previously worked for Example?",
    "answer_ref": {"scope": "employer:Example", "key": "previous_employment"}
  }],
  "evidence": ".yapply/execution/evidence/123-information.json"
}
```

Stages: `account`, `information`, `experience`, `questions`, `documents`, `review`.
Statuses: `in_progress`, `needs_input`, `blocked`, `ready_for_review`.
Blocker kinds: `user_answer`, `document`, `account_access`, `browser_control`, `eligibility`, `application_history`, `site_error`.

Only `user_answer` blockers carry an answer reference. A transcript requirement is a `document` blocker, not an inferred transcript or an availability question. CAPTCHA and unavailable browser controls remain explicit blockers. Empty blockers cannot accompany `needs_input` or `blocked`.

The URL must be on the reviewed destination's host. The supervisor must verify the employer and requisition on every page; a host match alone does not establish identity. Record a reviewed external redirect with `destination` first, then make a fresh checkpoint. A changed destination, document, tracker or evidence file is reported on resume and blocks using a stale checkpoint for a worker plan.

## Reuse verified answers

Save `answer <file.json>` only after checking the source supports the exact answer:

```json
{
  "scope": "employer:Example",
  "key": "previous_employment",
  "question": "Have you previously worked for Example?",
  "kind": "select",
  "value": "No",
  "source": "User response in the current conversation, with date/message reference"
}
```

This example is documentation, not a verified applicant fact. Answer keys are explicit semantic identifiers; the agent must not reuse a key for unrelated questions. Use `global` only for facts that apply across employers. Use `employer:<exact company from the manifest>` for employer history and `application:<slug>` for role-specific dates, location commitments, eligibility, consents and attestations. Keep work authorization and future sponsorship separate. Never turn missing history into “No,” infer consent, or use the demo's date.

Kinds are `text`, `select`, and boolean `checkbox`. Sources are required, but the program cannot verify their truth. Synthetic sources and credential-shaped records are rejected; the agent must never place passwords, one-time codes or tokens in answer values, evidence, plans or checkpoints. The store is private plaintext, not a password vault. Use the active browser's sign-in/session mechanism instead.

Changed answers require `answer <file.json> --replace`. Status receipts omit answer values. An answer resolves the need to ask again; it does not mark a browser field filled or a question completed.

A worker field can explicitly reference an answer instead of embedding a value/source:

```json
{"label": "Previously employed?", "kind": "select",
 "answer_ref": {"scope": "employer:Example", "key": "previous_employment"}}
```

`plan` resolves the value, checks the scope/control kind, and pins the answer fingerprint. If that answer later changes, `run` stops before launch. Review and attach the updated plan with `--replace`. The single-page worker itself remains usable separately with literal plans; answer invalidation is enforced by the batch runner, so run referenced plans through the batch runner.

## Page fills versus application completion

A checkpoint allows a worker plan for that exact observed page without demanding a résumé upload on every page. Any included attachment must still match the application's pinned documents. Without a checkpoint, the existing résumé requirement remains. A new checkpoint invalidates the prior page's mapping. Use `plan ... --replace` when mapping the next page.

The worker opens its dedicated browser profile. A native browser's login and tab are not automatically shared with it. When the active application is in a different browser, continue through that browser's available tools; do not launch a second profile and assume the login followed. This protocol preserves context between those actions but does not add login, custom-widget, iframe or page-navigation support to the worker.

A worker's `ready_for_review` means one page passed its checks. An application checkpoint can be `ready_for_review` only at the observed `review` stage, with a résumé upload, completed required questions, and no blockers. The supervisor must verify those observations against evidence. Neither record submits anything or marks a career tracker applied. The supervising browser agent can perform an authorized submission using the receipt protocol below; the Python form filler never clicks Submit.

## Validation boundary

Tests cover process restarts, selected application isolation, question consolidation, scoped answer use, stale-plan rejection, evidence/document changes, page-plan handoffs and screening limits. These verify local behavior. They do not demonstrate a successful multi-page employer application.

## ATS execution notes

These are supervisor procedures, not claims of universal ATS driver support. Inspect controls in the current page rather than assuming selectors or step counts.

- **Workday:** preserve the signed-in application session; verify requisition before account/profile changes. Check required employment-history questions, then information, experience, education, documents, questions and review in the order the actual employer presents. After Save and Continue, inspect the new heading and validation errors before calling progress saved.
- **SmartRecruiters:** commit city/autocomplete selections, verify the uploaded file appears, and open education/experience editors when offered. Inspect the next page before treating the initial profile as complete. Embedded form access through the host browser may work even when the Python inspector sees no fields.
- **Greenhouse, Lever and Ashby:** inspect required custom selects, uploads and employer questions; match exact displayed options. Required transcript, eligibility and consent fields remain explicit blockers when no supported answer/document exists.

An unavailable widget is a browser-control issue for the supervisor, not a missing user fact. Try the host's supported control once, inspect the outcome, and record a specific failure if it cannot proceed. Never spin through the entire queue because one form is blocked.

## Submission receipts and tracker synchronization

Only use these commands for an explicit submit authorization. The supervising agent owns the browser click; scripts record evidence and update trackers.

1. At the verified review checkpoint, write a unique evidence file and record `submission <slug> <attempt.json>` with `state: submission_attempted`, `authorization` referencing the user's instruction, and `evidence` pointing to that review observation. This returns an `attempt_id`. Do this before clicking once.
2. After the click, record an outcome with the same `attempt_id`, fresh `evidence`, and `state: submission_confirmed` plus the observed `confirmation` text/reference, or `state: submission_outcome_uncertain` when no confirmation was observed. Include `observed_at` when available.
3. Never retry an attempted/uncertain submission automatically. Inspect the employer portal. Only positive evidence of no submission may be recorded as `submission_not_found` with `confirmation` describing that observation before retrying.
4. Run `sync-submission <slug>` after confirmation. It verifies the evidence hash, then projects the receipt to both local trackers. If syncing fails, preserve the receipt and retry only the sync; never resubmit. Confirmed submission is terminal for this workflow.

Evidence files must remain immutable. Local receipt validation verifies record consistency, not truth of a browser observation; the supervisor must inspect the portal result.
