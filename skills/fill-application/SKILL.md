---
name: fill-application
description: Fill prepared applications from saved answers and saved role documents; immediately park blockers and continue the pending queue. Never resume a paused workspace without an explicit user instruction.
---

# Saved answers, saved documents, skip blockers

Use one current-chat executor and `scripts/application_supervisor.py`. The short
[protocol](../../docs/current-chat-pilot.md) defines commands and payloads.
Applications stay paused until the user explicitly resumes. Implementation or
testing is not resume authorization. Keep previous controllers stopped.

1. Read the saved queue and answer snapshot once. Compile only if absent or stale.
   Use the verified profile and applicable saved answers as factual authority.
   Preserve scope (employer, country, timeframe); do not reopen their evidence,
   browse for personal facts, question them again or invent missing facts.
2. Use the saved family/variant mapping and existing PDFs. `reuse` creates a small
   reference to those files. No per-role résumé writing, claim review, rendering,
   source investigation or packet approval. Missing/unsuitable documents mean
   park and continue; document maintenance is a separate user-directed task.
3. Select one pending application. Check the observed employer/role and obvious
   eligibility restrictions against saved facts. A closed, incompatible, duplicate
   or company-limit-held role is skipped. Do not investigate an uncertain blocker.
4. Resolve each observed page once from saved facts with `route-page`. A required
   answer missing or conflicting parks the row and releases ownership in that
   same command. An optional unknown stays blank. Collect missing questions in
   `needs`; do not stop to ask one question per application.
5. Use `savedPlan(page, resolution)` and the default `CodexExecutor`. A skip plan
   has no actions and cannot be applied. Batch supported text fields, select exact
   supported options, attach saved documents. Automatic Simplify is disabled.
   Check field values after entry, not the underlying facts again.
6. On any unsupported control, login failure, active CAPTCHA, required unapproved
   agreement, portal error or validation error: save one compact observation,
   `block`, preserve the tab when useful, select the next pending row. A saved
   login can be tried once through the browser UI; no troubleshooting. An already
   approved applicable acknowledgment may be accepted. No recovery loops, code
   fixes, new credentials or repeated submit attempts during execution.
7. Final check: correct role, required values, exact saved attachments. Preflight
   Submit, record review, attempt and consume once, click once, observe receipt,
   confirm and sync. No visible confirmation means uncertain, never submitted.

20 reported browser calls / 180 browser-interval seconds are hard ceilings, not
waiting allowances. A recognized blocker is parked immediately. The gate parks
an exhausted row automatically. Counters survive resume; no budget resets.
`recover` and `reject` retries are disabled. Revisiting a parked row requires a
recorded resolution; never cycle through the blocked queue automatically.

Keep all status and duplicate checks in the existing ledger. Do not start new
chats automatically. Report confirmed submissions and grouped blockers briefly.
Credentials and codes stay out of saved answers, evidence and reports. Follow the
host's actual UI confirmation policy; do not invent extra approval requirements.
