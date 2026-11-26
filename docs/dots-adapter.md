# Dots and Codex coordination

This document describes the native chat route. For a Dot that receives application events and invokes MCP tools directly, use [the Dot connector](dot-connector.md). Do not substitute a chat relay when the user requested that connector.

The integration uses an existing Dot-created local Codex chat as the browser worker. The coordinator communicates through native chat tools and reads shared durable receipts. `execution_control.py` stores commands; it cannot send messages, call a Dots API, or invoke a chat's browser tools. `dots_adapter.py` remains the optional local Python process launcher.

A connected Dot can create and continue local Codex tasks; local computer access is separate from other Codex connections. See the official [computer connection](https://learn.chatgpt.com/docs/dots/computers-and-apps) and [task documentation](https://learn.chatgpt.com/docs/dots/tasks-and-memory). Keep the connected computer online and the app open. Prior connection evidence does not establish current availability.

## Bind once

Find and inspect the actual worker with the native thread tools, then reuse its exact ID and host. The human must authorize sending messages to that chat. No new chat or scheduler is required. Below, `C` means `python3 <plugin>/scripts/execution_control.py --root <workspace>`:

```text
C bind --coordinator <this-chat-id> --worker-thread <existing-worker-id> --host <host-id> --batch <batch>
C status
C request probe --key <stable-unique-request-key>
```

Binding starts paused and does not alter application rows. Never replace a binding to bypass ownership. This private local store coordinates cooperating agents; it is not an authentication boundary against arbitrary scripts on the same account.

## Send and verify a probe

`request` returns a command ID with `state: prepared`. It does not send anything. Use `send_message_to_thread` to send the designated chat a narrow instruction containing the command ID, workspace, and installed skill path. For a probe, tell it to run:

```text
C probe <command-id> --worker-thread <its-actual-chat-id>
```

This acknowledges the command and writes a challenge response with zero browser actions. Do not run it in the coordinator and call it a remote test. Follow progress with `wait_threads`, then read `C show <id>` and verify `completed`, `probe_passed`, and the expected worker ID. If delivery fails, inspect the target and shared receipt before redelivering the same ID. A completed duplicate returns the same result. Never generate a new command because delivery was uncertain.

## Execute an authorized bounded batch

Resume after the human authorizes application work, recording that instruction:

```text
C resume --source <user-instruction-reference>
C request execute --key <stable-request-key> --slug <application-slug> --mode review
```

Repeat `--slug` for up to five selected applications. Submission requires `--mode submit --authorization <explicit-user-instruction-reference>`; review is the default. Scope is immutable. Missing personal facts must be collected, never guessed.

The worker reads the skill, accepts with `C accept <id> --worker-thread <its-id>`, and uses `C gate <id> --worker-thread <its-id> --slug <slug>` before each browser action group. Gate checks pause, ownership, scope and a five-minute heartbeat. Batch, process adapter and direct worker CLIs also enforce the gate. Use the batch runner with `--command-id <id> --worker-thread <its-id>`; do not bypass it through older scripts.

Before submission, gate with `--submit`, then follow [the submission receipt protocol](execution-workflow.md). Existing explicit authorization for the exact action should not be repeatedly requested. Host safety checks still apply.

## Results, interruption and pause

Finish with `C finish <id> --worker-thread <its-id> <result.json>`. Example:

```json
{"outcome":"needs_input","applications":[{"slug":"example-intern","outcome":"needs_input","reason":"Missing confirmed summer availability"}]}
```

Report every requested application once. Full review and submission results require matching durable records. Include receipt paths in the final report; omit answer values and credentials from routine progress reports.

`C pause --source <reason>` blocks the next browser action and cancels unaccepted commands. It does not undo an in-flight action or kill a browser. The coordinator should also send an authorized stop instruction when needed and wait for acknowledgment. An accepted command must report a paused/blocked result before another starts. A heartbeat older than five minutes becomes `outcome_uncertain`; inspect the worker and live portal before retry. `finish` may report the observed outcome after a stale heartbeat. Resume does not clear unresolved commands.

## Verification boundary

Local tests cover command identity, redelivery, worker scope, pause, stale heartbeats, CLI enforcement and evidence-backed results. A native probe additionally verifies delivery and shared workspace access at that moment. Neither proves ATS compatibility, authentication, uploads or a completed employer application. Verify those separately on authorized work.
