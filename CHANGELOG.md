# Changelog

## 0.4.3 — local development

- Allow the owning Dot to finish a user-paused command without changing its application checkpoint, so local resume does not deadlock. Submission receipts still require their actual outcome.
- Add an MCP regression test for pause, finish, resume and idempotent receipt retry.

## 0.4.2 — local development

- Add locally authorized MCP submit commands and typed submission observations. Review commands remain unable to submit.
- Persist an attempt before the Dot clicks, deny duplicate attempts, preserve uncertain outcomes, and sync trackers only from confirmed portal evidence.
- Allow the local controller to release a completed checkpoint while preserving progress and rejecting active workers.
- Add local scoped answer ingress without impersonating a native worker; deny replacing answers during active work.
- Carry live-run fixes for asynchronous tool continuation, independent field completion and browser handoff into the execution skill.

## 0.4.1 — local development

- Expose typed MCP checkpoint stages, statuses, blocker kinds and identity fields so a client can save real form progress without guessing the contract.
- Validate checkpoint shape before writing immutable evidence; invalid stage/status combinations no longer consume the request's evidence path.
- Include the resolved posting identifier and checkpoint contract when reading an application.

## 0.4.0 — local development

- Optional MCP 2.0 connector with callable application tools and signed, durable MCP Events. Callback verification, public-address pinning, retries, filters, expiry and secret rotation are covered by synthetic tests.
- MCP and native chat commands share one execution slot. Per-execution UUID ownership prevents duplicate event workers; stale execution requires reconciliation. Review checkpoints preserve evidence and never mark an application submitted.
- Private tunnel/custom plugin registration remains an account setup step. A local protocol test does not establish actual Dot connectivity.

## 0.3.0 — local development

- Native chat coordination with a bound worker, idempotent command receipts, a synthetic connection probe, pause gates and uncertain-outcome handling. No direct Dots API or hidden scheduler.
- Exact requisition checkpoints and explicit observed-versus-saved progress. Submission attempts and confirmations are separate records; only verified confirmations update trackers.
- Bound workspaces enforce the command scope in batch and worker entrypoints. Updated installed-skill guidance covers real multi-page supervision.

## Earlier unreleased work

- **Resume an application from the current conversation.** Durable page checkpoints and evidence history, one selected application per workspace, typed blockers, consolidated questions, and scoped reusable answers. Batch plans pin answer versions and reject stale values before launch. Page plans can omit résumé uploads when a checkpoint identifies the observed page. Screening history survives redirects. These are supervisor capabilities; real ATS completion remains unverified.

- **Bound screening, prioritize filling.** Parked roles now exhaust the pilot's screening budget instead of causing a zero-fill scan of the entire queue. Mapped forms run first; manual browser work blocks competing queue assignments.

- **Shared Dots batch queue.** One supervising task can process prepared packs with tracker reconciliation, pinned documents, saved receipts, explicit plan revisions and a three-application pilot limit. No per-application relay prompts or automatic submissions; real-form mapping still requires inspection.

- **Faster Dots results.** Routine runs explicitly use zero review delay; start waits briefly in code to return short jobs without another model turn. The seven-field synthetic resume pilot passed.

- **Dots local adapter.** Connected-computer skills can start a bounded worker and read run-ID status with heartbeat and duplicate-start protection. Account connection is not automatically granted or verified.

- **Async form-filling prototype.** Optional Playwright worker, private durable queue, exact field mappings, attachment hashes, compact exception reports, and a `fill-application` skill. Stops at review; does not submit or change trackers. A connected-computer Chrome pilot verified six synthetic fields and a PDF upload; the seven-field synthetic resume also passed; real ATS validation remains pending.

- **Install in Codex from GitHub.** A repository marketplace in `.agents/plugins/` makes `codex plugin marketplace add Faiz-k490/Yapply` work.
- **Ready for the plugin directories.** The Codex manifest now has listing copy, a privacy policy link, and logos drawn from the menu-bar mark. `scripts/build_plugin.py --zip` writes the OpenAI Plugins Directory upload.
- **Codex checks in CI.** CI runs OpenAI's plugin validator next to `claude plugin validate`.
- **Safer rebuilds.** When the bundle output is a symlink, `scripts/build_plugin.py --force` now replaces the link instead of deleting the folder it points to.
- **No crash on a broken profile.** `validate-application` now reports a profile whose `facts` is missing or not an array as a validation error instead of crashing with a traceback.

## 0.2.0

- **Try it with no personal data.** New `try-yapply` skill and `yapply demo` command build a fictional profile, validate it, and render a sample résumé PDF.
- **PDF résumés.** New `render-application` command renders validated résumés with ReportLab. The layout aligns every section to one text column.
- **Friendlier first run.** When ReportLab is missing, `demo` stops before creating any files and prints the exact install command for the Python that runs Yapply. The skills ask before installing anything.
- **Install from GitHub.** Added a Claude Code marketplace, so `/plugin marketplace add Faiz-k490/Yapply` works.
- **Open source.** Released under the MIT license, with contributing, security, and CI setup.
- **Checked README.** Tests verify the manifests agree on a version and that every figure in the README's metrics table matches the code.
- **Clean bundles.** `scripts/build_plugin.py` builds a plugin folder without tests, Git history, or private workspaces.

## 0.1.0

- First release: onboarding, job discovery, application preparation, and tracking skills, plus the provenance validator and opt-in telemetry.
