# Yapply privacy contract

Yapply is local-first. Career documents and application records stay inside the user's chosen workspace unless the user explicitly moves or shares them.

## Data that stays local

- identity and contact details;
- master-profile facts and evidence;
- job descriptions, employers, titles, and URLs;
- generated résumé and cover-letter content;
- application notes and tracker entries;
- file paths and filenames.

## Optional anonymous telemetry

Telemetry is disabled by default. A user must enable it and choose an HTTPS endpoint. Before sending, the CLI builds events from an allow-list; arbitrary properties are rejected.

Allowed fields are limited to:

- one-time event ID, event name, schema version, plugin version, and UTC calendar date;
- success or failure outcome;
- application status transitions;
- coarse count buckets such as `0`, `1`, `2-5`, `6-20`, or `21+`.

No career content is hashed and sent as a substitute for raw content. Hashing predictable values such as an employer or email address would not make them safely anonymous.

Events contain no stable installation or session identifier, so the collector cannot reconstruct an individual user's journey from the payload. A production collector must also discard source IP addresses and request logs rather than treating transport metadata as anonymous.

Users can inspect the exact queue with `yapply telemetry preview`, clear it with `yapply telemetry clear`, disable collection with `yapply telemetry disable`, or set `DISABLE_TELEMETRY=1` / `DO_NOT_TRACK=1` for an immediate override.

## Network behavior

The core workflow makes no provider API calls. In the core `yapply` CLI, `telemetry flush` is the only command that sends data, and it only sends previously previewable allow-listed events to the configured HTTPS endpoint.

The active executor uses the host's existing browser session. Authorized answers and documents may reach the selected employer before final submission. The local ledger, scoped answer bank, source hashes, page evidence and receipts live in the private workspace under `.yapply/execution`. This storage is plaintext, not a credential vault: passwords and one-time codes must never be saved there. Browser credentials stay in the host's supported sign-in flow.

The SQLite ledger is authoritative; JSON state and tracker files are repairable projections. Pausing stops future authorized action groups and click consumption but cannot cancel a browser action already in flight. Older experimental connectors and their source files are not distributed in the active plugin bundle.

## Who reads your files

The optional execution workflow also keeps reusable answers (including values and source references), application page checkpoints, and checkpoint evidence history in that private execution database. This is plaintext local storage, not a credential vault. Do not store passwords or one-time codes there. Answer values are returned through resolved worker plans or scoped MCP application reads; ordinary answer-save receipts and workflow status omit them.

The core workflow needs no server; the optional MCP connector runs a private local server. The AI agent you connect, such as Claude Code, Codex or a Dot, processes the permitted data under that provider's privacy terms. Job discovery excludes identity and contact details from searches.

## Retention

Yapply operates no hosted storage. Workspace files stay until you delete them, and deleting the `.yapply` folder removes Yapply's local workspace, including worker browser storage. This does not delete information already shared with an employer or other website. Queued telemetry events are removed from the queue once `yapply telemetry flush` sends them, or when you run `yapply telemetry clear`. How long a telemetry collector keeps events is up to whoever runs the endpoint you chose.

## Contact

Ask privacy questions in [GitHub issues](https://github.com/Faiz-k490/Yapply/issues). Report privacy bugs privately, as described in [SECURITY.md](SECURITY.md).
