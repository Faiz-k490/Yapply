"""Fixture-only Browser Harness transport. No queue or career workspace access.

The parent owns the daemon and gives every IPC caller a wall-clock timeout.
Calls always carry an explicit CDP session. Timeout revokes the driver; cleanup
closes only targets it created, then terminates only its own daemon process.
This is a capability experiment, not an enabled application executor.
"""
from __future__ import annotations

import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import urlsplit

HARNESS_VERSION = '0.1.13'
# Import only IPC, not the CLI or its editable helpers, recording or tracing.
IPC_PROGRAM = '''
import json, os, sys
from browser_harness import _ipc
req = json.load(sys.stdin)
conn, token = _ipc.connect(os.environ['BU_NAME'], timeout=1)
try:
    conn.settimeout(float(os.environ['YAPPLY_RPC_TIMEOUT']))
    print(json.dumps(_ipc.request(conn, token, req)))
finally:
    conn.close()
'''


class ProbeError(RuntimeError):
    pass


def installed_version():
    try:
        return importlib.metadata.version('browser-harness')
    except importlib.metadata.PackageNotFoundError:
        return None


def local_endpoint(value):
    if value is None:
        return None  # Harness's supported local Chrome discovery.
    parsed = urlsplit(value)
    if (parsed.scheme not in ('http', 'ws') or parsed.hostname not in ('127.0.0.1', 'localhost', '::1')
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise ProbeError('local_cdp_endpoint_required')
    return value


def isolated_environment(directory, endpoint=None):
    root = Path(directory).resolve()
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('BH_', 'BU_', 'BROWSER_HARNESS_', 'BROWSER_USE_', 'PYTHON'))}
    env.update(BU_NAME='yapply-probe', BH_HOME=str(root / 'home'),
               BH_CONFIG_DIR=str(root / 'config'), BH_RUNTIME_DIR=str(root / 'ipc'),
               BH_TMP_DIR=str(root / 'logs'), BH_AGENT_WORKSPACE=str(root / 'helpers'),
               BH_TELEMETRY='0', BROWSER_HARNESS_TELEMETRY='0', ANONYMIZED_TELEMETRY='false',
               BH_TAB_MARKER='0', BU_AUTOSPAWN='0', BU_BROWSER_ID='',
               BU_CDP_URL='', BU_CDP_WS='', PYTHONDONTWRITEBYTECODE='1')
    if endpoint:
        env['BU_CDP_WS' if endpoint.startswith('ws:') else 'BU_CDP_URL'] = local_endpoint(endpoint)
    for part in ('home', 'config', 'ipc', 'logs', 'helpers'):
        (root / part).mkdir(parents=True, mode=0o700, exist_ok=True)
    return env


def stop_process(process):
    if process is None:
        return
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2)


class HarnessDriver:
    def __init__(self, directory, fixture_origin, endpoint=None, seconds=120):
        origin = urlsplit(fixture_origin)
        if origin.scheme != 'http' or origin.hostname != '127.0.0.1' or not origin.port:
            raise ProbeError('fictional_loopback_fixture_required')
        self.origin = fixture_origin.rstrip('/')
        self.env = isolated_environment(directory, local_endpoint(endpoint))
        self.deadline = time.monotonic() + seconds
        self.daemon = None
        self.log = None
        self.targets = set()
        self.revoked = False
        self.counts = {}

    def rpc(self, request, timeout=5):
        """Separate caller per request; caller death does NOT imply daemon drain."""
        if request.get('method'):
            method = request['method']
            self.counts[method] = self.counts.get(method, 0) + 1
        env = dict(self.env, YAPPLY_RPC_TIMEOUT=str(timeout + 1))
        try:
            result = subprocess.run([sys.executable, '-c', IPC_PROGRAM], input=json.dumps(request),
                                    text=True, capture_output=True, env=env, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise ProbeError('ipc_caller_timeout') from exc
        if result.returncode:
            raise ProbeError('ipc_caller_failed')  # Never echo arbitrary page/exception contents.
        try:
            response = json.loads(result.stdout)
        except ValueError as exc:
            raise ProbeError('invalid_ipc_response') from exc
        if not isinstance(response, dict) or 'error' in response:
            raise ProbeError('cdp_request_failed')
        return response

    def start(self):
        if installed_version() != HARNESS_VERSION:
            raise ProbeError('pinned_harness_missing')
        self.log = open(Path(self.env['BH_TMP_DIR']) / 'process.log', 'ab')
        self.daemon = subprocess.Popen([sys.executable, '-m', 'browser_harness.daemon'],
                                       env=self.env, stdin=subprocess.DEVNULL,
                                       stdout=self.log, stderr=self.log)
        until = min(self.deadline, time.monotonic() + 40)
        while time.monotonic() < until:
            if self.daemon.poll() is not None:
                raise ProbeError('daemon_start_failed')
            try:
                pong = self.rpc({'meta': 'ping'}, timeout=1)
                if pong.get('pid') == self.daemon.pid and pong.get('pong') is True:
                    return
            except ProbeError:
                pass
            time.sleep(.1)
        raise ProbeError('chrome_attachment_timeout')

    def cdp(self, method, session=None, timeout=5, **params):
        if self.revoked:
            raise ProbeError('dispatch_revoked')
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            self.revoked = True
            raise ProbeError('probe_deadline_exhausted')
        if not method.startswith(('Target.', 'Browser.')) and not session:
            raise ProbeError('explicit_session_required')
        try:
            return self.rpc({'method': method, 'session_id': session, 'params': params},
                            timeout=min(timeout, remaining)).get('result', {})
        except ProbeError:
            self.revoked = True
            raise

    def new_page(self, path):
        # Only the fixture server belonging to this invocation is navigable.
        if not path.startswith('/') or path.startswith('//') or '?' in path or '#' in path:
            raise ProbeError('fixture_path_required')
        url = self.origin + path
        target = self.cdp('Target.createTarget', url=url)['targetId']
        self.targets.add(target)
        session = self.cdp('Target.attachToTarget', targetId=target, flatten=True)['sessionId']
        page = FixturePage(self, target, session, url)
        page.wait('document.readyState === "complete" && !!document.querySelector("#fixture")')
        page.check()
        return page

    def close(self):
        """Revoke first. Closing owned pages cancels renderer work; caller kill alone cannot."""
        self.revoked = True
        closed = True
        shutdown_acknowledged = self.daemon is None
        if self.daemon and self.daemon.poll() is None:
            for target in list(self.targets):
                try:
                    result = self.rpc({'method': 'Target.closeTarget', 'params': {'targetId': target}}, timeout=2)
                    closed = result.get('result', {}).get('success') is True and closed
                except ProbeError:
                    closed = False
            try:
                shutdown_acknowledged = self.rpc({'meta': 'shutdown'}, timeout=3).get('ok') is True
                # Let the daemon close its own dedicated blank tab before a
                # bounded process termination fallback.
                self.daemon.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
            except ProbeError:
                pass
        elif self.targets:
            closed = False
        stop_process(self.daemon)
        if self.log:
            self.log.close()
        return {'owned_targets_closed': closed,
                'daemon_shutdown_acknowledged': shutdown_acknowledged,
                'owned_daemon_stopped': self.daemon is None or self.daemon.poll() is not None}


class FixturePage:
    def __init__(self, driver, target, session, url):
        self.driver, self.target, self.session, self.url = driver, target, session, url

    def evaluate(self, expression, timeout=5, await_promise=False):
        result = self.driver.cdp('Runtime.evaluate', self.session, timeout=timeout,
                                 expression=expression, returnByValue=True, awaitPromise=await_promise)
        if result.get('exceptionDetails'):
            raise ProbeError('fixture_evaluation_failed')
        return result.get('result', {}).get('value')

    def check(self):
        if self.evaluate('location.href') != self.url:
            self.driver.revoked = True
            raise ProbeError('fixture_destination_changed')

    def wait(self, expression, seconds=5):
        until = min(self.driver.deadline, time.monotonic() + seconds)
        while time.monotonic() < until:
            if self.evaluate(expression):
                return
            time.sleep(.05)
        raise ProbeError('fixture_condition_timeout')

    def node(self, selector):
        self.check()
        doc = self.driver.cdp('DOM.getDocument', self.session)['root']['nodeId']
        node = self.driver.cdp('DOM.querySelector', self.session, nodeId=doc, selector=selector)['nodeId']
        if not node:
            raise ProbeError('fixture_control_missing')
        return node

    def key(self, key, code=None, commands=None):
        self.check()
        params = dict(key=key, code=code or key)
        virtual = {'Tab': 9, 'Enter': 13, 'Home': 36, 'ArrowDown': 40, 'a': 65}.get(key)
        if virtual is not None:
            params['windowsVirtualKeyCode'] = virtual
        if commands:
            params['commands'] = commands
        self.driver.cdp('Input.dispatchKeyEvent', self.session, type='keyDown', **params)
        params.pop('commands', None)
        self.driver.cdp('Input.dispatchKeyEvent', self.session, type='keyUp', **params)

    def fill(self, selector, value):
        node = self.node(selector)
        self.driver.cdp('DOM.focus', self.session, nodeId=node)
        self.key('a', 'KeyA', ['selectAll'])
        self.check()
        self.driver.cdp('Input.insertText', self.session, text=value)
        self.key('Tab')
        if self.evaluate(f'document.querySelector({json.dumps(selector)}).value') != value:
            raise ProbeError('bulk_input_readback_mismatch')

    def click(self, selector):
        self.driver.cdp('DOM.scrollIntoViewIfNeeded', self.session, nodeId=self.node(selector))
        self.check()
        box = self.evaluate('(() => { const e = document.querySelector(' + json.dumps(selector) +
                            '); if (!e || e.disabled || !e.getClientRects().length) return null; '
                            'const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2}; })()')
        if not box:
            raise ProbeError('fixture_click_target_missing')
        for kind in ('mousePressed', 'mouseReleased'):
            self.check()
            self.driver.cdp('Input.dispatchMouseEvent', self.session,
                            type=kind, button='left', clickCount=1, **box)

    def select_second(self, selector):
        self.driver.cdp('DOM.focus', self.session, nodeId=self.node(selector))
        self.key('Home')
        self.key('ArrowDown')
        self.key('Tab')

    def upload(self, selector, path):
        self.driver.cdp('DOM.setFileInputFiles', self.session,
                        nodeId=self.node(selector), files=[str(Path(path).resolve())])
