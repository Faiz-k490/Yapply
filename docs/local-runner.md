# Local runner capability experiment

The source now has a foreground **fictional-only** browser probe. It does not
read a career workspace, select a real application, change the pause policy, or
ship in the active plugin bundle. Supervisor integration follows browser
acceptance; `run` and `submit` commands are intentionally not available yet.

## Run from a terminal that permits localhost and package installation

Use Python 3.11 or newer and a separate environment. From the repository root:

```sh
uv venv .venv-runner
uv pip install --python .venv-runner/bin/python -r requirements-runner.txt
.venv-runner/bin/python scripts/application_runner.py doctor
.venv-runner/bin/python scripts/application_runner.py probe --report output/runner-probe.json
```

The dependency is pinned to [Browser Harness 0.1.13](https://pypi.org/project/browser-harness/0.1.13/).
The probe checks the installed version before starting it. It uses the package's
daemon and IPC directly, so it does not load editable helpers, CLI recording,
helper tracing, or model APIs. This private IPC dependency is isolated in
`harness_driver.py` and must be rechecked before changing the pin.

Enable Chrome's supported local connection through
`chrome://inspect/#remote-debugging` if necessary, and accept Chrome's connection
prompt. The probe allows 40 seconds for attachment. It does not launch another
Chrome profile or use cloud fallback. An existing local debugging endpoint can
also be specified with `--cdp-url http://127.0.0.1:9222`.
[Upstream connection instructions](https://github.com/browser-use/browser-harness/blob/main/install.md)

Reports are never overwritten. Use a different report filename for another run.
Exit code 0 means doctor is ready or the automatic fixture checks passed; exit
code 2 means blocked or failed. `doctor` does not contact Chrome.

## What the experiment exercises

One program starts a random-token localhost fixture, attaches to Chrome, and
fills a fictional application with text replacement, a 1,000-character field,
blur handlers, native and dependent selects, a custom dropdown, radios, and two
PDF uploads. The server checks the actual upload bytes and submitted values;
the browser receipt must match the server receipt. No model steps intervene.

The probe changes the foreground tab and keeps operating on its explicit
session, creates a new IPC caller for every request, rejects a stale session,
observes an upload failure and an unknown required field, and tests timeout
revocation. The unknown-field case only tests observation; it is not yet a
supervisor/resolver acceptance test.

The interruption test first proves a delayed fictional submission is armed in
Chrome, then times out its caller. It closes that owned tab and waits beyond the
scheduled action to check that no receipt arrives. Killing a caller alone does
not cancel work already sent to Chrome. Cleanup closes only probe-created tabs
and stops only the probe's daemon; it never calls `Browser.close`.

Routine JSON reports contain counts, timings, capabilities, and stable failure
codes, not field contents or existing tab URLs. Temporary dependency logs and
fictional documents are removed when the probe exits. Dependency telemetry is
disabled in an isolated configuration directory.

## Acceptance still required

An automatic fixture pass is **not completion of Milestone 1**. Confirm that the
intended existing Chrome account sessions remain usable, compare the measured
1,000-character timing and primitive count with the previous executor fixture,
and review cancellation/cleanup evidence. Existing-tab presence is checked;
login state is not inspected. A dispatched real submission would remain
uncertain even after closing its tab.

On this build's restricted execution environment, Browser Harness is absent and
localhost listeners are denied. Browser checks therefore report `not_tested`;
offline tests cannot upgrade that result to a browser pass. Do not activate a
live runner or switch browser libraries based on an environment block alone.

Offline verification:

```sh
python3 -m unittest discover -s tests -p test_runner_probe.py -v
node --test tests/test_runner_fixture.mjs
```

## Independent source repairs

`ProfileAnswers` now accepts the selected application and derives email from the
same family/contact variant used by `packet.reuse`. Both saved PDFs must match
the catalog hashes. Missing variants, missing email metadata, or changed PDFs
stop email resolution; they cannot fall back to the default email. `route-page`
takes the selection from its ledger row. Standalone `resolve`/`resolve-page`
requests can supply an `application` object with `family` and `contact_variant`.

New answer snapshots use schema 3. Changing only `execution_paused` preserves
the snapshot; other policy fields, profile edits, master edits, and answer-bank
edits remain pinned. Pause authority is still checked live by the supervisor.
Existing schema-2 snapshots retain their original strict validation until an
explicit compile during authorized setup. The private snapshot has not been
recompiled, and the selected runtime has not been replaced.
