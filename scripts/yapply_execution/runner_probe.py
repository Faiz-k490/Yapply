"""One-program, fictional browser acceptance experiment; never reads career data."""
from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import threading
import time

from .harness_driver import HARNESS_VERSION, HarnessDriver, ProbeError, installed_version

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / 'tests/fixtures/runner/application.html'
PDF = REPO / 'tests/fixtures/executor/synthetic-resume.pdf'
ESSAY = 'Fictional project evidence. ' * 40
ESSAY = ESSAY[:1000]
VALUES = dict(name='Jordan Example', essay=ESSAY, country='US', state='IL',
              team='Engineering', available='Yes')
CASES = ('success', 'dependent', 'upload-failure', 'unknown', 'interrupted')
CHECKS = ('attachment', 'form_flow', 'bulk_input', 'dependent_controls', 'target_binding',
          'caller_restart', 'stale_session_rejected', 'upload_failure', 'unknown_required',
          'timeout_revocation', 'browser_preserved', 'cleanup')


def doctor():
    version = installed_version()
    checks = {'python': sys.version_info >= (3, 11),
              'harness_pin': version == HARNESS_VERSION,
              'fixture_assets': FIXTURE.is_file() and PDF.is_file()}
    try:
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            sock.listen(1)
        checks['loopback_server'] = True
    except OSError:
        checks['loopback_server'] = False
    return dict(schema_version=1, status='ready_for_probe' if all(checks.values()) else 'blocked',
                expected_harness=HARNESS_VERSION, installed_harness=version,
                checks=checks, browser_acceptance='not_tested', live_applications_enabled=False)


class FixtureServer:
    def __init__(self):
        self.base = '/' + secrets.token_hex(16)
        self.receipts = []
        self.uploads = set()
        self.lock = threading.Lock()
        self.pdf = PDF.read_bytes()
        self.html = FIXTURE.read_text()
        self.server = None
        self.thread = None

    def accept_upload(self, case, field, body):
        if case == 'upload-failure' or case not in CASES or field not in ('resume', 'cover') or body != self.pdf:
            return False
        with self.lock:
            self.uploads.add((case, field))
        return True

    def submit(self, case, payload):
        with self.lock:
            if (case not in ('success', 'dependent', 'interrupted') or payload.get('values') != VALUES
                    or any((case, field) not in self.uploads for field in ('resume', 'cover'))
                    or payload.get('events', {}).get('blur', 0) < 2
                    or any(r['case'] == case for r in self.receipts)):
                return None
            receipt = {'case': case, 'receipt': 'fixture-' + secrets.token_hex(8)}
            self.receipts.append(receipt)
            return receipt

    def start(self):
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self, status, body, content_type='application/json'):
                body = body.encode()
                self.send_response(status)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                case = self.path.removeprefix(fixture.base + '/form/')
                if not self.path.startswith(fixture.base + '/form/') or case not in CASES:
                    self.respond(404, '{}'); return
                self.respond(200, fixture.html.replace('__CASE__', case).replace('__BASE__', fixture.base), 'text/html; charset=utf-8')

            def do_POST(self):
                try:
                    length = int(self.headers.get('Content-Length', '0'))
                except ValueError:
                    self.respond(400, '{}'); return
                if not 0 < length <= 1_000_000 or not self.path.startswith(fixture.base + '/'):
                    self.respond(400, '{}'); return
                body = self.rfile.read(length)
                parts = self.path[len(fixture.base) + 1:].split('/')
                if len(parts) == 3 and parts[0] == 'upload':
                    accepted = fixture.accept_upload(parts[1], parts[2], body)
                    self.respond(200 if accepted else 422, json.dumps({'complete': accepted})); return
                if len(parts) == 2 and parts[0] == 'submit':
                    try:
                        payload = json.loads(body)
                        receipt = fixture.submit(parts[1], payload) if isinstance(payload, dict) else None
                    except (ValueError, TypeError, AttributeError):
                        receipt = None
                    self.respond(200 if receipt else 422, json.dumps(receipt or {'error': 'rejected'})); return
                self.respond(404, '{}')

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return 'http://127.0.0.1:' + str(self.server.server_port)

    def close(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=2)


def fill_fixture(page, resume, cover):
    page.fill('#name', VALUES['name'])
    started = time.monotonic()
    before = dict(page.driver.counts)
    page.fill('#essay', ESSAY)
    bulk = {'characters': len(ESSAY), 'seconds': round(time.monotonic() - started, 3),
            'cdp_primitives': sum(page.driver.counts.values()) - sum(before.values()),
            'insert_text_calls': page.driver.counts.get('Input.insertText', 0) - before.get('Input.insertText', 0)}
    page.select_second('#country')
    page.wait('!document.querySelector("#state").disabled')
    page.select_second('#state')
    page.click('#custom'); page.click('#engineering'); page.click('#yes')
    for selector, document in (('#resume', resume), ('#cover', cover)):
        page.upload(selector, document)
        page.wait(f'document.querySelector({json.dumps(selector + "-status")}).textContent === "complete"')
    metrics = json.loads(page.evaluate('document.querySelector("#metrics").textContent'))
    if metrics['essayInput'] != 1 or metrics['blur'] < 2 or bulk['insert_text_calls'] != 1:
        raise ProbeError('bulk_input_events_failed')
    bulk['input_events'] = metrics['essayInput']
    return bulk


def probe(endpoint=None):
    report = doctor()
    report['environment_status'] = report['status']
    report['milestone_1'] = 'incomplete_pending_browser_acceptance'
    report['capabilities'] = {name: 'not_tested' for name in CHECKS}
    report['acceptance'] = 'blocked'
    if report['status'] == 'blocked':
        return report
    fixture = FixtureServer()
    driver = None
    started = time.monotonic()
    stage = 'attachment'
    try:
        origin = fixture.start()
        # A short runtime path avoids the macOS Unix socket path-length limit.
        with tempfile.TemporaryDirectory(prefix='yap-', dir='/tmp') as temporary:
            driver = HarnessDriver(temporary, origin, endpoint)
            try:
                driver.start()
                report['browser'] = driver.cdp('Browser.getVersion').get('product')
                original = {t['targetId'] for t in driver.cdp('Target.getTargets')['targetInfos'] if t['type'] == 'page'}
                report['capabilities']['attachment'] = 'passed'
                resume, cover = Path(temporary) / 'resume.pdf', Path(temporary) / 'cover-letter.pdf'
                resume.write_bytes(fixture.pdf); cover.write_bytes(fixture.pdf)
                stage = 'form_flow'
                page = driver.new_page(fixture.base + '/form/success')
                sentinel = driver.new_page(fixture.base + '/form/unknown')
                # Change the foreground target while continuing on the bound session.
                driver.cdp('Target.activateTarget', targetId=sentinel.target)
                report['bulk_input'] = fill_fixture(page, resume, cover)
                report['capabilities']['bulk_input'] = 'passed'
                if sentinel.evaluate('document.querySelector("#name").value') != 'Replace this text':
                    raise ProbeError('writes_retargeted')
                report['capabilities']['target_binding'] = 'passed'
                page.click('#submit')
                page.wait('document.querySelector("#receipt").textContent.startsWith("fixture-")')
                if len(fixture.receipts) != 1 or page.evaluate('document.querySelector("#receipt").textContent') != fixture.receipts[0]['receipt']:
                    raise ProbeError('server_receipt_mismatch')
                report['capabilities']['form_flow'] = 'passed'
                # Every RPC starts a new caller; repeated readback uses the same explicit session.
                page.check()
                report['capabilities']['caller_restart'] = 'passed'
                stage = 'dependent_controls'
                dependent = driver.new_page(fixture.base + '/form/dependent')
                fill_fixture(dependent, resume, cover)
                dependent.click('#submit')
                dependent.wait('document.querySelector("#receipt").textContent.startsWith("fixture-")')
                if len(fixture.receipts) != 2:
                    raise ProbeError('dependent_receipt_missing')
                report['capabilities']['dependent_controls'] = 'passed'
                stage = 'unknown_required'
                if not sentinel.evaluate('document.querySelector("#unknown").required && !document.querySelector("#unknown").value'):
                    raise ProbeError('unknown_required_not_observable')
                report['capabilities']['unknown_required'] = 'passed'
                stage = 'upload_failure'
                failed = driver.new_page(fixture.base + '/form/upload-failure')
                failed.upload('#resume', resume)
                failed.wait('document.querySelector("#resume-status").textContent === "failed"')
                report['capabilities']['upload_failure'] = 'passed'
                stage = 'stale_session_rejected'
                # Raw RPC here: a deliberately stale session must fail without killing the probe.
                try:
                    driver.rpc({'method': 'Input.insertText', 'session_id': 'invalid-yapply-probe-session', 'params': {'text': 'WRONG TARGET'}})
                except ProbeError as exc:
                    if str(exc) != 'cdp_request_failed':
                        raise
                else:
                    raise ProbeError('stale_session_accepted')
                if sentinel.evaluate('document.querySelector("#name").value') != 'Replace this text':
                    raise ProbeError('stale_session_retargeted')
                report['capabilities']['stale_session_rejected'] = 'passed'
                stage = 'timeout_revocation'
                interrupted = driver.new_page(fixture.base + '/form/interrupted')
                fill_fixture(interrupted, resume, cover)
                # Deliberately schedule a future fictional submit inside Chrome. Killing
                # only the waiting caller leaves it live, so close our targets as well.
                try:
                    interrupted.evaluate('new Promise(resolve => {document.querySelector("#fixture").dataset.pending="armed"; setTimeout(() => {document.querySelector("#submit").click(); resolve(true);}, 5000);})', timeout=.5, await_promise=True)
                except ProbeError as exc:
                    if str(exc) != 'ipc_caller_timeout':
                        raise
                else:
                    raise ProbeError('interruption_did_not_timeout')
                if not driver.revoked:
                    raise ProbeError('timeout_did_not_revoke')
                armed = driver.rpc({'method': 'Runtime.evaluate', 'session_id': interrupted.session,
                                    'params': {'expression': 'document.querySelector("#fixture").dataset.pending === "armed"',
                                               'returnByValue': True}}, timeout=1)
                if armed.get('result', {}).get('result', {}).get('value') is not True:
                    raise ProbeError('pending_operation_not_demonstrated')
                # Close the target with pending work first, before any other cleanup.
                response = driver.rpc({'method': 'Target.closeTarget', 'params': {'targetId': interrupted.target}}, timeout=2)
                if response.get('result', {}).get('success') is not True:
                    raise ProbeError('pending_target_close_failed')
                driver.targets.remove(interrupted.target)
                time.sleep(5.1)
                if any(r['case'] == 'interrupted' for r in fixture.receipts):
                    raise ProbeError('late_submission_after_revoke')
                report['capabilities']['timeout_revocation'] = 'passed'
                current = driver.rpc({'method': 'Target.getTargets'})['result']['targetInfos']
                if not original.issubset({t['targetId'] for t in current}):
                    raise ProbeError('existing_browser_target_lost')
                report['capabilities']['browser_preserved'] = 'passed'
            finally:
                report['cleanup'] = driver.close()
                report['capabilities']['cleanup'] = 'passed' if all(report['cleanup'].values()) else 'failed'
                report['cdp_primitives'] = driver.counts
            report['status'] = 'completed'
            report['acceptance'] = 'passed' if all(v == 'passed' for v in report['capabilities'].values()) else 'failed'
            report['browser_acceptance'] = report['acceptance']
    except KeyboardInterrupt:
        report['status'] = 'interrupted'
        report['acceptance'] = 'failed'
        report['failure'] = 'user_interrupted_probe'
    except (ProbeError, OSError, KeyError, ValueError) as exc:
        report['status'] = 'failed'
        report['acceptance'] = 'failed'
        if report['capabilities'][stage] != 'passed':
            report['capabilities'][stage] = 'failed'
        report['failure'] = str(exc) if isinstance(exc, ProbeError) else type(exc).__name__
        report['browser_acceptance'] = 'failed'
    finally:
        fixture.close()
    report['seconds'] = round(time.monotonic() - started, 3)
    report['server_receipts'] = len(fixture.receipts)
    report['fixture_sha256'] = hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    report['milestone_1'] = 'incomplete_pending_existing_login_verification_and_baseline_comparison'
    report['limits'] = ['Fixture capability result only; no ATS or supervisor integration tested.',
                        'Cancellation closes owned tabs; already dispatched submissions remain uncertain.',
                        'Existing tab presence checked; account login validity is not inspected.',
                        'Browser Harness remains an experimental, optional dependency.']
    return report
