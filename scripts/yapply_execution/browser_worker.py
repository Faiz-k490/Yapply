"""Private line-oriented browser worker. Only a synthetic loopback origin is allowed."""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import select
import signal
import sys
import threading
import time
from urllib.parse import urlsplit

from .state import ExecutionError, canonical


def main():
    from playwright.sync_api import sync_playwright
    options = json.loads(sys.stdin.readline())
    origin = options["origin"]
    parsed = urlsplit(origin)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port or parsed.path:
        raise ExecutionError("synthetic_origin_required")
    # Inherited lock prevents a replacement service until this worker is gone.
    lock_fd = options["lock_fd"]
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    parent_pid = os.getppid()

    def reap_orphan():
        while True:
            time.sleep(0.25)
            if os.getppid() != parent_pid:
                # Browser processes inherit this worker's dedicated process group.
                os.killpg(os.getpgrp(), signal.SIGKILL)

    threading.Thread(target=reap_orphan, daemon=True).start()
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(options["profile"], channel="chrome", headless=options["headless"], service_workers="block")
        context.set_default_timeout(4000)
        submit_allowance = 0
        submission_requests = 0

        def route_request(route):
            nonlocal submit_allowance, submission_requests
            if not route.request.url.startswith(origin + "/"):
                return route.abort()
            if route.request.url == origin + "/submit" and route.request.method == "POST":
                submission_requests += 1
                if submit_allowance != 1:
                    return route.abort()
                submit_allowance = 0
                # Chromium can internally retry a continued POST after a connection reset.
                # Forward the page's original request once through Playwright's supported
                # no-retry transport, without inventing or modifying its URL or payload.
                try:
                    response = route.fetch(max_retries=0, max_redirects=0, timeout=4000)
                    if 300 <= response.status < 400:
                        return route.abort()  # No unreviewed redirect may replay the POST.
                    return route.fulfill(response=response)
                except Exception:
                    return route.abort()
            route.continue_()

        context.route("**/*", route_request)
        page = context.pages[0] if context.pages else context.new_page()
        response = page.goto(origin + "/health", wait_until="domcontentloaded")
        if not response or response.headers.get("x-yapply-synthetic") != options["nonce"]:
            raise ExecutionError("unverified_synthetic_portal")
        print(canonical({"ready": True}), flush=True)
        used_attempts = set()

        def identity():
            if not page.url.startswith(origin + "/"):
                raise ExecutionError("destination_changed")
            if page.get_by_role("heading", name="Example Robotics", exact=True).count() != 1:
                raise ExecutionError("employer_mismatch")
            if page.locator("#requisition").inner_text() != "SYN-001":
                raise ExecutionError("requisition_mismatch")

        while True:
            # Pump Playwright while idle so the user's takeover navigations and
            # request routes work even when the service is waiting for approval.
            if not select.select([sys.stdin], [], [], 0)[0]:
                try:
                    page.wait_for_timeout(50)
                except Exception:
                    break
                continue
            line = sys.stdin.readline()
            if not line:
                break
            try:
                req = json.loads(line)
                op = req["operation"]
                if op == "open":
                    page.goto(origin + "/apply", wait_until="domcontentloaded")
                    identity()
                    result = {"page": "information"}
                elif op == "set":
                    identity()
                    field = page.get_by_label(req["label"], exact=True)
                    if field.count() != 1:
                        raise ExecutionError("ambiguous_field")
                    kind = req["kind"]
                    if kind == "select":
                        field.select_option(label=req["value"])
                        value = field.input_value()
                    elif kind == "file":
                        path = Path(req["value"]).resolve()
                        if Path(options["root"]) not in path.parents:
                            raise ExecutionError("document_outside_workspace")
                        field.set_input_files(str(path))
                        value = field.evaluate("e=>e.files[0].name")
                    elif kind == "checkbox":
                        field.set_checked(req["value"])
                        value = field.is_checked()
                    elif kind == "text":
                        field.fill(req["value"])
                        value = field.input_value()
                    else:
                        raise ExecutionError("unsupported_operation")
                    expected = Path(req["value"]).name if kind == "file" else req["value"]
                    if value != expected:
                        raise ExecutionError("field_readback_mismatch")
                    result = {"verified": True}
                elif op == "advance":
                    identity()
                    page.get_by_role("button", name="Continue to review", exact=True).click()
                    page.wait_for_url(origin + "/review")
                    identity()
                    result = {"page": "review"}
                elif op == "inspect_review":
                    identity()
                    if page.url != origin + "/review":
                        raise ExecutionError("not_review_page")
                    result = {"answers": {key: page.get_by_label(label, exact=True).input_value() for key, label in
                                          (("name", "Full name"), ("email", "Email"), ("relocate", "Willing to relocate"))},
                              "document_sha256": page.locator("#upload").get_attribute("data-sha256"),
                              "filename": page.locator("#upload").inner_text(),
                              "declaration": page.locator("#declaration").locator("..").inner_text(),
                              "checked": page.locator("#declaration").is_checked()}
                elif op == "submit":
                    identity()
                    attempt = req["attempt_id"]
                    if attempt in used_attempts or page.url != origin + "/review":
                        raise ExecutionError("never_repeat_submit")
                    used_attempts.add(attempt)
                    submit_allowance = 1
                    page.get_by_role("button", name="Submit application", exact=True).click()
                    try:
                        page.wait_for_url(origin + "/receipt", timeout=2000)
                        result = {"receipt": json.loads(page.locator("#receipt").inner_text()), "submission_requests": submission_requests}
                    except Exception:
                        result = {"outcome": "uncertain", "submission_requests": submission_requests}
                elif op == "reconcile":
                    response = page.goto(origin + "/receipt", wait_until="domcontentloaded")
                    identity()
                    result = {"receipt": json.loads(page.locator("#receipt").inner_text())} if response.status == 200 else {"outcome": "uncertain"}
                elif op == "snapshot":
                    path = Path(req["path"]).resolve()
                    if Path(options["root"]) not in path.parents:
                        raise ExecutionError("evidence_outside_workspace")
                    page.screenshot(path=str(path), full_page=True)
                    path.chmod(0o600)
                    result = {"saved": True}
                elif op == "hang":
                    time.sleep(3600)  # Synthetic watchdog fault injection.
                elif op == "close":
                    print(canonical({"ok": True}), flush=True)
                    break
                else:
                    raise ExecutionError("unknown_operation")
                print(canonical({"ok": True, "result": result}), flush=True)
            except Exception as exc:
                # Do not echo browser exception messages containing form values.
                print(canonical({"ok": False, "error": str(exc) if isinstance(exc, ExecutionError) else type(exc).__name__}), flush=True)
        context.close()


if __name__ == "__main__":
    main()
