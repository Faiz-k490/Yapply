# Saved-only sequential execution

The default route uses existing answers and role PDFs, fills supported controls,
and immediately parks blockers. One current-chat executor, existing SQLite ledger,
no automatic chat handoffs. The old experimental controllers remain stopped.

## Pause and authority

Check `.yapply/execution/control.json` before browser work. Either the on-disk or
ledger pause stops selection, gates and click consumption. Only an explicit user
resume instruction permits `enable` with `{explicit_resume:true, source:"..."}`.
Editing code, compiling answers, preparing references and local tests do not
resume applications. Never reset budgets or replay attempts through a new chat.

Use `application_supervisor.py --root WORKSPACE --pilot RUN --owner OWNER COMMAND`.
`init --file manifest.json` uses 1–20 existing queue rows with slug, company, role,
requisition, URL, family and contact_variant. Retain the original submission
authorization and source_queue. Do not rediscover the backlog. `select --slug SLUG`
checks duplicates and obtains exclusive ownership. Blocked rows are excluded from
normal selection. `resume` needs a concrete `resolution`; missing facts and budget
exhaustion cannot be cleared by changing owners or run names.

In the career workspace, `pipeline/run_manifest.py` reads the configured
`saved_scope` directly in saved-only mode. It excludes saved holds, duplicates and
rows already owned by a run. Its `existing_pending` list identifies work to finish
in existing runs before making another manifest. It does no network checks,
per-role source review or PDF generation.

## Saved documents

`reuse --file document-input.json` takes:

```json
{
  "application": {
    "slug":"example-123", "company":"Example", "requisition":"123",
    "url":"https://employer.example/jobs/123", "family":"software-engineering",
    "contact_variant":"default"
  },
  "destination":"/absolute/workspace/applications/example-123/saved-packet.json"
}
```

It selects the existing pair from `output/role-library/catalog.json`, checks its
saved output hashes and writes a small reference packet. It does not render,
regenerate or re-review factual claims. A missing family/variant/file or changed
PDF is a blocker; park it. Use the saved contact variant's email in the form too.
Do not infer eligibility from having a document. Check the observed role and any
explicit requirements against saved facts; skip a mismatch or unresolved limit.

Legacy sealed packets remain readable. New execution uses saved-library packets;
`seal` belongs to separate document preparation. Changes to private profile facts
do not invalidate an unchanged library PDF. Refreshing the library is separate
work after a document-relevant profile update, never an application-time repair.

## Saved answers and immediate parking

Compile `answers/snapshot.json` once if absent/stale. It retains original scopes,
constraints and sources. Submission tracker updates no longer invalidate personal
facts; history questions and duplicate protection still read current trackers.
Refresh after changes to facts, saved answers or policy. The host does not need to
read the full snapshot or every source file on every page.

`route-page --file page-input.json` takes `{slug, snapshot, page, context, evidence}`.
`page` is the helper's read-only observation; `evidence` is its saved local path.
Optional affiliates and source values preserve existing supported semantics.
This returns exact-control `answers`, `unresolved`, `skipped_optional` and a
`disposition`. A required unknown, conflict, or unsupported prefilled value yields
`skip`: the same command records the blocker, clears answers and releases ownership.
A missing optional answer stays blank. An empty response is not permission to
invent a fact. Use `needs` for grouped questions after the run; no repeated prompts.
`resolve-page` is available for read-only lookup without changing a row.

Other observed blockers use `block --slug SLUG --file blocker.json`:
`{kind, reason, evidence, needs_user}`. Save one compact observation with no secrets.
Use needs_login, needs_account, captcha, email_code, binding_terms,
unknown_question, validation, portal_broken, posting_closed, budget or interrupted.
Continue the next pending row immediately. Preserve a tab with `markHandoff()` only
when returning to that exact page will be useful. No speculative recovery.

## Supported browser path

Import the current versioned bundle's `scripts/host_browser_helpers.mjs` through
CUA. Use `EXECUTOR_REVISION` to identify it. Fresh physical paths avoid module
caching; query-string imports do not work. All DOM evaluation is read-only and all
writes use the host's documented UI APIs. No separate browser driver.
The locally tested grouped revision is `20261026-forms-v4`. A cached earlier revision
must not execute applications. Local replay bundles are test artifacts only.

Default `CodexExecutor` strategy is `saved-only`. Automatic Simplify returns
`disabled_use_saved_answers` without opening or inspecting the extension.
Use `savedPlan(page, resolution)`; missing required answers, unsupported required
controls or active gates return a skip plan with no writes. The executor rejects
partial plans. Optional unknown values stay empty; an unsourced existing value
must not silently pass into a submission.

Inspect a newly reached page until stable (at most two observations); use
`allowBlankForm` only for an observed blank new form. Resolve saved answers and
build the complete `savedPlan` and dispatch closure **before requesting a gate**:

```js
const actionPlan = savedPlan(observedPage, savedResolution);
const dispatch = executor.prepareGroup(actionPlan, {
  uploads: [{selector: observedResumeSelector, label: observedResumeLabel,
             files: [savedResumePath]}]
});
// Now obtain the real supervisor gate outside CUA, bind its one-shot result to
// executor.guard, and immediately invoke the already composed dispatch.
const verified = await dispatch();
```

`prepareGroup` performs no browser work and obtains no receipt. Its returned
closure is one-shot, including on failure. `apply` executes one bounded group of
up to 20 independent fields/uploads: one authorization, one observation before
all writes and one afterward. All controls prevalidate before the first write.
The saved plan checkpoints all observed fields and role headings, including
already verified and optional controls. A change before dispatch rejects the plan
before writes; unexpected changes outside the group fail its final audit. Keep
this checkpoint in memory; do not log its values as primitive metrics.
Text uses native `fill` plus `Tab` to commit blur handlers. There are currently
**no documented keyboard-only widget exceptions**; unsupported widgets park,
rather than automatically falling back to sequential typing. `applyTextBatch`
uses the same path and retains its eight-text-field bound.
For a collapsed country dropdown sourced as `contact.country`, saved ISO `US`
may match one observed equivalent: US, USA, United States, or United States of
America. Multiple equivalents or no equivalent parks the row. Other answers still
require an exact observed label; this is not fuzzy matching or a new personal fact.

Never group a control with a later control whose meaning, options, visibility or
requiredness it changes. Put that control in its own group, inspect and resolve
the resulting page before composing the next group. Changed form structure or
failed value/file verification stops the group. A successful group stores its
final observation but leaves readiness false; inspect once more before later
dependent work. Missing required answers still prevent partial plans.

Receipts match run/slug/owner and expire in 60 seconds. Check age immediately
before every write, including blur, custom-option selection and chooser upload.
The host guard must return a newly acquired real supervisor result once, then
clear it. Never generate or refresh a production receipt timestamp in JavaScript.
Use an object whose property is updated between CUA calls, so the guard's closure
reads the same mailbox; do not rely on rebinding a captured scalar in the REPL:

```js
const inbox = {pending: null};
const guard = async request => {
  const bound = inbox.pending;
  inbox.pending = null;
  if (!bound || bound.event !== request.event) throw Error('host_receipt_required');
  return bound.receipt;
};
// Construct CodexExecutor with this guard and prepare the phase first.
// Immediately after the real supervisor returns:
inbox.pending = {event: 'gate', receipt: realSupervisorResult};
await dispatch();
// The submission phase similarly binds the real consume result, once.
```

Gate acquisition and browser dispatch remain separate host tool calls today:
run them consecutively, with no plan construction, source reading or commentary
between them. The browser helper has no shell/ledger bridge. A fixture callback
that creates a local synthetic gate in the dispatch call proves helper ordering,
not elimination of that production host boundary.

For a supported single-page form, aim for three browser phases: inspect/prepare,
fill/upload/audit, then final review/consume/submit/confirmation. Shell ledger
calls, setup, changing dependent controls and extra observations still count;
three phases is not a claim of three total tools or model turns. Record host calls
and primitives separately. `lastGroupMetrics` reports attempted authorization,
observation, read and write counts plus gate/first-write timestamps, even on
failure. It does not replace ledger charging or the 20-call/180-second ceilings.
If a group fails or the page stays unsettled, block immediately. Do not debug in
the execution loop.

Try an available saved login once through browser UI. If it fails or needs user
input, park. No password extraction, creation, resets or codes in evidence. Use
already authorized acknowledgments; unresolved host-required consent parks the
row. Host policy applies to active challenges and binding agreements.

## One final check and one submission

Preflight the unique visible Submit control. `review` takes company, requisition,
URL, required_complete, values_verified, upload_verified and source_verified;
the latter means values came from the saved source, not a new factual audit.
Include saved `packet`, `documents:{resume,cover_letter}`, answer_snapshot,
observed_filenames and one final `evidence` observation. Set cover_letter_field to
present or absent; for absent, use that same observation as
cover_letter_absence_evidence. Do not claim an absent upload was sent.

`attempt` rechecks local file identity and duplicates and returns attempt_id.
`consume` checks ownership/pause and grants one click. Keep it adjacent to
`CodexExecutor.submit`. Observe confirmation, then `confirm` with attempt_id,
confirmation text, URL and evidence; `sync` records it in both trackers.
An exception, timeout or lack of receipt stays uncertain. No second click.
Review and confirmation URLs must retain the job's path/query identity and
origin. Tracking-only parameters may differ. Greenhouse's existing host alias
and explicit confirmation suffixes are supported; another job on the same host
is rejected. An unfamiliar redirect is not permission to broaden this check.

## Limits and maintenance

Saved-only mode allows at most 20 reported browser calls and 180 cumulative
browser-interval seconds per application. Those ceilings do not authorize waiting
at a known blocker. An exhausted `gate` parks the row and returns
`{allowed:false, disposition:"skip"}`. `recover` and validation retry via `reject`
are disabled. Stopping is always possible while paused. Maintenance stays in
separate, explicitly authorized work. No automatic successor chats or background
continuation. Local fixture results prove only the tested behaviors, not live
submission performance.

## Profile field matching

The matcher projects city, school, degree, discipline, GPA and education date
components from the saved profile/master and applicable saved answers. Date
components are scoped to observed education controls; multiple degree records
remain explicit. Saved date overrides and conflicts retain their precedence.
The observed Scale AI enrollment/cohort and May/June-start availability questions
use the existing enrollment, graduation and summer-window facts. An explicit
summer period in the question supplies missing period context; it never overrides
a conflicting period or employer/application scope.

Collapsed dropdowns return `option_pending: true`: the fact is known, while the
displayed choice must still be observed before selecting it. With supplied options,
the matcher requires one supported exact/equivalent label and never selects an
unrelated degree, location or school. Local replay of the captured Scale AI form
resolves all 13 required fields; no employer page or submission was used for this
regression check.

## Form observer repair (2026-10-26)

The observer traverses rendered SmartRecruiters SPL shadow roots, scopes native
IDs by tag, and reads Epic field-group labels, required markers, native radio
values, legacy React Select controls and visible upload proxies. These paths
have captured-DOM regression tests; this is not proof of employer submission.
Use `withApplicationGate(tab, identity, receipt, operation)` for navigation: the
identity is the selected row, receipt is the actual supervisor result, and every
write calls the supplied beforeWrite callback. It prevents stale mutable REPL
executor bindings between roles. Build grouped field plans before gating.

The v4 follow-up projects Epic number-input education months as numbers, selects
a sourced radio choice with one click and verifies its deselected peers, and
accepts the observed Workday en-US/apply routes only when the tenant and entire
job path remain identical. These are local regression results, not live acceptance.
Workday segmented dates still require an observed calendar interaction; direct
fill produced an invalid date in the live Adobe draft. Do not use navigation
callbacks to bypass the saved plan's unsupported-control rejection. A required
date with no verified interaction remains a blocker.
