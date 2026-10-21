# V2 execution service

The first architecture increment implements an owned browser session and a complete synthetic application cycle. It uses a real local HTTP portal, an uploaded fictional PDF, explicit packet approval, a server-side receipt, and a separate tracker projection. It does not connect to real employers or modify the career workspace.

## Run a complete demonstration

From the repository root, with the existing core and optional worker dependencies available:

```bash
python3 scripts/execution_service.py --root /tmp/yapply-v2-demo demo
```

Choose a new directory each time. The demo creates fictional data and records an approval by `synthetic-test-user`; this is not human approval for any real application. Default browser mode is headless. Add `--headed` to see Chrome.

The returned receipt reports the server's actual submission count, confirmed state, tracker synchronization, browser operation count, elapsed run time, and zero model calls. The directory retains `packet.json`, `review.png`, immutable confirmation JSON, `run-receipt.json`, `tracker.json`, and the service and portal databases. The synthetic portal deliberately does not deduplicate repeated submissions, so the test catches repeated POSTs.

## Review and approve interactively

```bash
python3 scripts/execution_service.py --root /tmp/yapply-v2-review init
python3 scripts/execution_service.py --root /tmp/yapply-v2-review serve
```

Open the printed local review URL. The service launches visible Chrome when you choose **Prepare form**. Inspect the answer summary, résumé PDF, and prepared form. **Approve this packet** records approval of its exact hash; **Submit approved packet** verifies and submits it. Approval alone does not click Submit.

**Take over browser** suspends automation. **Return control** reinspects the form. **Stop browser** kills owned execution without discarding a submission intent. **Reconcile outcome** inspects the portal's receipt and never resubmits. Use Ctrl-C in the terminal to close the service. The browser has a ten-minute hold limit.

The review endpoint binds only to loopback. Mutations require the bearer credential, matching Origin and Host, and JSON content. The credential is removed from the visible page URL after loading. Keep the original printed link to reopen the page. The model does not possess an approval endpoint in this prototype.

## Fault demonstrations

Use a distinct output directory for each run:

```bash
python3 scripts/execution_service.py --root /tmp/yapply-v2-lost demo --scenario lost-response
python3 scripts/execution_service.py --root /tmp/yapply-v2-before demo --scenario before-click
python3 scripts/execution_service.py --root /tmp/yapply-v2-watchdog demo --scenario watchdog
```

| Scenario | Expected outcome |
| --- | --- |
| Normal | One server submission, confirmed receipt, tracker applied |
| Lost response | Server accepts then resets the connection; a new service/browser observes the receipt; still one submission |
| Before click | Intent is durable, worker is killed before the click, server count remains zero, outcome stays uncertain |
| Watchdog | Worker hangs; watchdog kills it; no submission or applied tracker entry |

The before-click case deliberately stays uncertain. A missing receipt is not treated as permission to click again. This prototype has no API to override that state automatically.

## Submission transport finding

The initial reset test produced two server POSTs from one browser click. A route handler counting JavaScript-level requests did not prevent the browser's internal transport retry. The final fixture adapter consumes one submission allowance and forwards the page-generated request through `route.fetch(max_retries=0, max_redirects=0)`, then returns its response to the page. It preserves the original request URL and body, blocks further attempts, and treats transport failure as uncertain. Service workers are disabled for this controlled fixture.

This uses Playwright's documented request-routing API and explicit retry controls. [Route.fetch documentation](https://playwright.dev/python/docs/api/class-route#route-fetch)

This is validated for the synthetic endpoint, not arbitrary ATS traffic. A real adapter must recognize its actual final request and demonstrate equivalent behavior, including redirects and session handling. The service cannot promise exactly-once delivery to a third-party employer. Do not generalize the fixture endpoint or blindly intercept all employer POSTs.

## Implementation

| Module | Responsibility |
| --- | --- |
| `scripts/execution_service.py` | Synthetic initialization, demonstration, interactive serving, status |
| `scripts/yapply_execution/state.py` | Packet hashes, approvals, SQLite transitions, durable budgets, intents, evidence and outbox |
| `scripts/yapply_execution/service.py` | Exclusive service lock, action gateway, process watchdog, preparation and reconciliation |
| `scripts/yapply_execution/browser_worker.py` | Dedicated Chrome profile, line-oriented RPC, exact field checks, restricted network, orphan cleanup |
| `scripts/yapply_execution/fixture.py` | Multi-page fictional portal with uploaded bytes and durable receipts |
| `scripts/yapply_execution/review.py` | Local packet review, approval/revocation, takeover and stop controls |

The lock is inherited by the worker, preventing a replacement service from starting while an old worker remains alive. The worker watches its parent and kills its dedicated process group if orphaned. Startup reconciliation occurs only after acquiring exclusive ownership. Browser RPCs have independent timeouts, bounded replies, and an external watchdog.

Default limits are 300 action groups and 1,200 seconds per application. For this first slice, elapsed time includes approval holds while the browser is retained; this conservative accounting differs from the proposed active-time-only ledger. Each field action includes readback, and operation counts therefore describe action groups rather than individual low-level Playwright calls. Time spent after stopping is not charged. Counters survive restart and packet updates. Outcome reconciliation is limited to three attempts, each with at most 30 seconds of startup plus 10 seconds of observation. Recording receipts and repairing trackers remain possible afterward.

The service uses existing optional Playwright and core ReportLab dependencies. It has no inference backend, API credentials, recurring automation, or new runtime dependency. New code is included by the existing plugin packager; installing or publishing a plugin is a separate action.

## Verification

```bash
python3 -m unittest discover -s tests -v
YAPPLY_V2_BROWSER_TESTS=1 python3 -m unittest discover -s tests -p test_execution_service.py -v
claude plugin validate . --strict
```

The browser suite exercises actual local Chrome and HTTP traffic. It covers normal and interrupted submissions, duplicate-submit rejection, session retention, takeover, and parent-process death. State and HTTP tests cover expired/revoked approval, changed documents, mismatched receipts, budget persistence, tampered evidence, tracker-only repair, and origin/authentication checks.

## Remaining architecture work

This is the synthetic vertical slice, not a production batch executor. Real ATS adapters, normalized global facts and consolidated intake, model interpretation, migration of the 34 applications, automatic batch selection, legacy tracker projection, and employer confirmation acceptance tests are not implemented here. The existing live workflow stays paused and unmodified.

The next gate is one supported real application: inspect its current form, resolve its actual missing facts, implement and test its minimal adapter, and present its complete packet for user approval. No synthetic approval, source, or fact can migrate into that packet.
