# Bound worker commands

For Dots coordination, read [dots-adapter.md](dots-adapter.md) first. Bound workspaces require an accepted command and worker identity for mutations. The real browser agent follows [execution-workflow.md](execution-workflow.md), including exact requisition checks and submission receipts. The Python filler still stops at one-page review.

# Shared batch queue for Dots

For work controlled from the current conversation, use the [execution workflow](execution-workflow.md). It adds durable application/page checkpoints, scoped reusable answers, typed blockers, and `checkpoint`, `resume`, `release`, `questions`, and `answer` commands. The same queue remains compatible with the Dots launcher.

One ongoing Dots task coordinates a private queue. The script persists progress and runs already mapped forms without another prompt per application. The supervising agent still inspects unfamiliar forms, verifies answers and reviews evidence. This is not a Dots API connection, a scheduler, or unattended submission.

Run the scripts on the computer connected to Dots with its existing permissions. This coding session can import and inspect the same local queue. It cannot dispatch a message to a Dot or inherit its computer permission. Do not bypass host restrictions if browser startup fails.

## Prepare a batch

Create a private JSON manifest:

```json
{
  "schema_version": 1,
  "batch": "october-pilot",
  "pilot_limit": 3,
  "entries": [{
    "slug": "example-intern",
    "url": "https://employer.example/apply/123",
    "company": "Example",
    "role": "Intern",
    "documents": {"resume": "applications/example/resume.pdf"}
  }]
}
```

Paths resolve from the private workspace. Import pins each document hash. Identical imports preserve progress; changed manifests need a new batch name. Never include passwords in manifests, plans, evidence, command arguments, or logs. Optional `.yapply/execution/account.json` contains only the user-confirmed account email and its source. It does not change résumé contact details.

Use `python3 <plugin>/scripts/batch_queue.py --root <workspace> --batch <batch>` followed by:

- `import <manifest.json>`: populate the queue, reconciling both trackers when present.
- `next`: reconcile a pending worker receipt and return the next eligible application, document paths and account email.
- `plan <slug> <plan.json> [--replace]`: validate and queue a plan built from actual form inspection. Its destination and documents must match this batch item; synthetic sources are rejected.
- `run --headed --limit 3`: fill mapped applications sequentially. Each launch waits in code up to 15 seconds; a longer job returns `running`. Call `next` later to reconcile it, without relaunching. Review hold is zero.
- `status`: read saved counts and per-item results, without starting work.
- `park <slug> --state closed|needs_input|unsupported --reason <reason> --evidence <file>`: preserve the reason for skipping a form and continue with others.
- `destination <slug> <url> --evidence <file>`: after observing a redirect and verifying the same employer/requisition, save the final form URL. Evidence must be a file in the workspace. Inspect again and use `plan --replace` if a worker plan already exists. This command records the agent's review; it cannot verify the evidence semantically.

One coordinator holds the batch lock. A worker has its own browser lock. All batch states and receipts are in the existing SQLite execution store, separate from career tracker statuses. Tracker conflicts and changed PDFs exclude a row before browser use. No career tracker is marked applied by this script. A host startup error stops the current run instead of exhausting the queue.

## Supervisor loop

Read `fill-application/SKILL.md` and run `next`. Check the current posting, employer and eligibility before transmitting any answers. Use the user's existing authorization; do not request approval for each already-authorized application. Inspect the actual form with `application_worker.py inspect` or the available permitted browser tools. Map only verified answers; reuse the pinned PDFs. Account signup, login, CAPTCHA, custom widgets and multi-page flows remain agent/browser handoffs, not capabilities of the single-page worker.

Save a plan in the private execution/plans directory, attach it with `plan`, and call `run`. Check the screenshot and receipt. Continue with `next` without asking the user to relay routine commands. Mapped plans take priority over opening more postings. `needs_resolution` means the screening budget is exhausted: work on an already inspected application and consolidate missing answers. Do not continue screening the rest of the manifest. `waiting_for_manual_application` means another coordinator is working on a form; do not compete with that browser session. Never turn missing or unsupported controls into guessed answers.

The pilot limits both screening outcomes and distinct worker attempts to three by default. Parked, closed and unsupported forms count toward screening, so zero fills cannot turn into an unlimited screening loop. Already mapped plans can still run after that screening limit, subject to the separate worker-attempt limit. At the limit, report evidence, timings and blockers. `ready_for_review` verifies one page, not submission, durable form storage or multi-page completion. Chrome closes after the screenshot; reopening may need a refill. Expansion and submission need a separately implemented and verified next stage.

If the process is interrupted after launch but before its receipt is saved, the row is marked interrupted and must be inspected before an explicit plan replacement. Completed forms are not automatically rerun. Browser access is not established by importing a queue or writing a handoff.
