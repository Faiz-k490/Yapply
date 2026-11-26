# Dot connector: MCP tools and events

This optional server exposes the private application workspace through MCP 2.0 (`2026-07-28`): ten callable tools and two webhook event types. A locally authorized command creates a durable event; the subscribed Dot reads the application, operates its own browser, and saves checkpoints through MCP. This path has no worker-chat relay.

This version supports **review** and explicitly authorized **submit** commands, including missing-answer and blocked outcomes. The Dot performs browser actions; the connector records authority, a pre-click attempt and observed results. It cannot inherit local Chrome into a cloud Dot or establish that an employer saved a form. Successful webhook delivery alone does not establish a working Dot connection.

## Install

Use Python 3.10+ in a separate environment:

```sh
python3 -m venv /absolute/path/to/yapply-mcp-venv
/absolute/path/to/yapply-mcp-venv/bin/python -m pip install -r requirements-mcp.txt
/absolute/path/to/yapply-mcp-venv/bin/python scripts/dot_connector.py \
  --root /absolute/path/to/private-workspace init --batch existing-batch
```

Initialization creates `.yapply/execution/mcp-config.json` with a random connection principal, allowed batches and private bearer token. It creates no application command and refuses to overwrite existing configuration. Keep this file private; never paste the token into chat or commit it. Local filesystem permissions protect configuration and subscription secrets; storage is not encrypted at rest.

Run the server over stdio:

```sh
/absolute/path/to/yapply-mcp-venv/bin/python scripts/dot_connector.py \
  --root /absolute/path/to/private-workspace serve
```

Stdio trusts its launching process. For remote access, use an authenticated **Secure MCP Tunnel scoped to the owner's personal organization/workspace**. Every caller admitted by that tunnel receives the configured owner's access. This is a single-owner connector, not a multiuser authorization service. Do not share its tunnel with members who should not access the workspace.

Alternatively, `serve --transport http --port 8769` listens on loopback with bearer authentication on every MCP request, including discovery and events. The token is loaded from the private configuration. This is for clients that can securely supply an Authorization header; it is not an OAuth or public hosting implementation.

## Connect the actual Dot

Follow the [Secure MCP Tunnel guide](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) and [custom MCP connection guide](https://developers.openai.com/plugins/deploy/connect-chatgpt). The account needs a real tunnel ID and Platform permissions. Supply its runtime credential privately through the official client's supported environment, never through chat or a committed file.

```sh
tunnel-client runtimes connect --alias yapply --profile yapply \
  --tunnel-id YOUR_ACTUAL_TUNNEL_ID \
  --runtime-api-key file:/absolute/path/to/private-runtime-key \
  --mcp-command '/absolute/path/to/yapply-mcp-venv/bin/python /absolute/path/to/yapply/scripts/dot_connector.py --root /absolute/path/to/private-workspace serve'
tunnel-client runtimes status yapply --json
```

Use a private runtime credential with Tunnels Read and Use permissions. The managed runtime must report `process_running`, `healthy` and `ready` before proceeding. This verifies transport health, not Dot tool execution. Do not restart or replace an executing application while updating the connector; finish or checkpoint that execution first, then restart the runtime and rescan the cloud plugin's capabilities.

Register a custom MCP server in ChatGPT Plugins using that tunnel, install it, and inspect the tools/events. Importing the local skills into Codex does not register a cloud plugin.

Configure the intended Dot once to subscribe to `yapply.connection.test` for the selected batch and acknowledge its event ID with `yapply_acknowledge_event`. Emit a harmless test:

```sh
python scripts/dot_connector.py --root /absolute/path/to/private-workspace \
  test-event --batch existing-batch
python scripts/dot_connector.py --root /absolute/path/to/private-workspace status
```

Verify discovery, callback verification, signed delivery and the acknowledgment tool call in the **actual Dot's activity**. The server records authenticated acknowledgment but cannot identify a Dot from a self-reported client name. Never label a synthetic client test as a live Dot test. Once verified, subscribe that Dot to `yapply.command.ready` for the same batch.

## Queue and execute

An authorized local controller or preparation workflow can enqueue a selected application without sending a chat prompt:

```sh
python scripts/dot_connector.py --root /absolute/path/to/private-workspace enqueue \
  --batch existing-batch --slug prepared-application --key stable-request-key \
  --source 'Reference to the actual user instruction authorizing this review'
```

The command shares the native chat command slot. Active or uncertain work blocks a new command. A paused native binding stops MCP work. No fabricated chat/Dot ID is used. The local controller chooses authorized roles; subscribing to an event cannot expand authority.

For each command, the Dot:

1. Reads `yapply_list_commands` and `yapply_get_application`. A delayed event can reference cancelled or completed work. Reads alone do not grant browser action.
2. Calls `yapply_start_command` with a fresh random UUID `execution_id`, retained for retries and every mutation. Another execution cannot claim it. `already_accepted` means inspect current state, not repeat prior clicks.
3. Calls `yapply_execution_gate` before every browser action group and within five minutes. A stale heartbeat requires local reconciliation; it never launches a replacement automatically.
4. Verifies company, role and requisition in the live browser. Uses profile/answers only where their sources support the exact question. Completes independent supported fields and authorized uploads before stopping for missing answers, then gathers all required unanswered questions together. Retrieves pinned PDFs with `yapply_get_document`, saves through host file tools, and verifies hashes before upload. Unsupported file handling becomes a blocker, never a claimed upload.
5. Records observed ATS redirects with `yapply_record_destination`. Saves each page through `yapply_save_checkpoint` using a stable request ID and concise observation. Evidence is attributed to the MCP client, not independently attested by the server. Exclude passwords, tokens, answer values and arbitrary local paths.
6. Records `needs_input` for missing personal facts/consent, `blocked` for access/tool/site failure, or `ready_for_review` for the full review page with required answers and resume verified. For review mode, calls `yapply_finish_command` with the matching outcome and stops. Submit mode follows the receipt procedure below.

Checkpoint fields are `identity` (`company`, `role`, `requisition_id`), `stage`, `status`, `url`, `page`, `tab_id`, `observed_at`, `completed_fields` (labels only), `resume_uploaded`, `required_questions_complete`, `blockers` and `save_state`. The tool schema exposes all permitted values and required fields. Use stage `information` for personal/profile fields and status `in_progress` for unfinished work without a blocker. `needs_input` and `blocked` require a concrete blocker; `ready_for_review` requires stage `review`, both completion booleans and no blockers. See [execution workflow](execution-workflow.md) for blocker semantics. `observed_only` and `server_saved` remain distinct. Only confirmed submission receipts can mark trackers applied. Newly confirmed answers enter through local `dot_connector.py answer --batch existing-batch --file private-answer.json` using the answer format in the execution workflow. This ingress preserves source and scope, returns no answer values, and does not mark a browser field complete. `--replace` requires inactive execution so an in-flight fill cannot silently use an old answer. There is no remote tool that can assert human confirmation.

## Submission and switching applications

Submission authority must come from the human user, including any declarations that require confirmation at action time. It cannot be created by an MCP call or inferred from a prepared document. After reviewing the concrete application, the local controller can enqueue `--mode submit` with `--source` referencing that actual authorization. The command returns this source to the Dot; review mode remains the default.

1. Resume the same form, verify identity and existing attachments, fill only confirmed declarations, and save a complete `review/ready_for_review` checkpoint.
2. Call `yapply_record_submission` with a stable request ID and `receipt.state: submission_attempted` **before** clicking. The server checks submit mode, unchanged review/documents and absence of an unresolved earlier attempt, and stores the local authorization.
3. Click once only if this response has `may_click_submit: true`. A repeated receipt returns the same attempt ID with `may_click_submit: false`. A lost response or interruption requires inspecting the portal; never assume no click occurred.
4. Use `yapply_execution_gate` with `intent: observe` after the attempt. Record `submission_confirmed` only with visible portal confirmation and the same attempt ID. Otherwise record `submission_outcome_uncertain`. `submission_not_found` requires positive portal evidence before an active execution may attempt again.
5. Finish with the matching receipt outcome. Confirmation is durable before tracker updates. If tracker sync fails, retry the same finish call; it only repeats synchronization. An unresolved or confirmed attempt blocks a new queued application command for that role. Reconcile a completed uncertain command locally from actual portal evidence before authorizing any replacement.

The receipt and browser click cannot be atomic across systems. This protocol fails closed after an interrupted attempt rather than promising exactly-once delivery to an employer.

A finished `needs_input`, `blocked` or `ready_for_review` application can be deliberately parked without losing its checkpoint:

```sh
python scripts/dot_connector.py --root /absolute/path/to/private-workspace release \
  --batch existing-batch --slug prepared-application
```

Release refuses an active or uncertain worker. It does not raise the screening budget or choose a different role automatically.

If a host tool yields a running cell, wait on that same cell through completion, including after resolving a permission prompt. Inspect the live result before another upload and refresh the execution gate. A yielded call is unfinished work, not a final result. Before ending a turn, retain unfinished form tabs through the host browser's documented handoff API and renew turn-scoped marks for all unfinished applications. A checkpoint cannot retain browser memory or establish an employer save. If a tab disappears, inspect the reopened form before claiming prior values still exist.

## Delivery and recovery

Subscriptions are owner/filter scoped, idempotent, expire within one day and support secret rotation. HTTPS callbacks require public resolved IPs pinned during TLS, challenge verification and Standard Webhooks signatures. Redirects are not followed. Status omits callback URLs and signing secrets.

The durable outbox retries transient failures up to eight times. Event IDs and occurrence timestamps stay stable while signature timestamps refresh. HTTP 410 disables the subscription; 413 is terminal for that delivery. Delivery is at least once and can arrive out of order. A 2xx is only delivery acknowledgment. Matching events from the previous day can arrive after subscription/restart; historical cursor replay is unsupported.

Stopping the server stops tools and dispatch. Unsubscribe cancels pending delivery; an in-flight request may finish. Existing control pause stops the next cooperative browser action group. While the local controller is paused, the owning Dot may finish its command as `paused`; this preserves existing checkpoints without claiming employer progress or successful completion. A submission receipt must still be reconciled using its actual outcome. After a disconnection or interrupted action, inspect the browser and record its state before locally authorizing a replacement command. Local resume becomes available after the interrupted command is finished.

Run `python -m unittest discover -s tests -p 'test_dot_connector.py' -v` with MCP dependencies installed. Tests use fictional jobs and a signed fixture callback. Live acceptance additionally requires the real tunnel, plugin, Dot subscription and supported browser/file tools.
