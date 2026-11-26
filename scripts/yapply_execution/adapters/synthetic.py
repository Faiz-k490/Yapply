"""Original synthetic portal behavior, isolated from live adapters."""
import json
from pathlib import Path
from ..state import ExecutionError


class SyntheticAdapter:
    def __init__(self, page, options):
        self.page, self.options, self.origin = page, options, options["origin"]
        self.used_attempts = set()
        self.submit_allowance = self.submission_requests = 0
        self.allowed_hosts = {"127.0.0.1"}

    def startup(self):
        response = self.page.goto(self.origin + "/health", wait_until="domcontentloaded")
        if not response or response.headers.get("x-yapply-synthetic") != self.options["nonce"]:
            raise ExecutionError("unverified_synthetic_portal")

    def route_request(self, route):
        origin = self.origin
        if not route.request.url.startswith(origin + "/"):
            return route.abort()
        if route.request.url == origin + "/submit" and route.request.method == "POST":
            self.submission_requests += 1
            if self.submit_allowance != 1:
                return route.abort()
            self.submit_allowance = 0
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



    def check_identity(self):
        page, origin = self.page, self.origin
        if not page.url.startswith(origin + "/"):
            raise ExecutionError("destination_changed")
        if page.get_by_role("heading", name="Example Robotics", exact=True).count() != 1:
            raise ExecutionError("employer_mismatch")
        if page.locator("#requisition").inner_text() != "SYN-001":
            raise ExecutionError("requisition_mismatch")

    def execute(self, req):
        page, options, origin = self.page, self.options, self.origin
        used_attempts = self.used_attempts
        op = req["operation"]
        identity = self.check_identity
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
            self.submit_allowance = 1
            page.get_by_role("button", name="Submit application", exact=True).click()
            try:
                page.wait_for_url(origin + "/receipt", timeout=2000)
                result = {"receipt": json.loads(page.locator("#receipt").inner_text()), "submission_requests": self.submission_requests}
            except Exception:
                result = {"outcome": "uncertain", "submission_requests": self.submission_requests}
        elif op == "reconcile":
            response = page.goto(origin + "/receipt", wait_until="domcontentloaded")
            identity()
            result = {"receipt": json.loads(page.locator("#receipt").inner_text())} if response.status == 200 else {"outcome": "uncertain"}
        else:
            raise ExecutionError("unknown_operation")
        return result
