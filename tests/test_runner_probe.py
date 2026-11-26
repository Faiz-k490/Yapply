"""Offline failure-boundary tests. These do not certify a browser connection."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from yapply_execution.harness_driver import (HarnessDriver, ProbeError, HARNESS_VERSION,
                                            isolated_environment, local_endpoint)
from yapply_execution.runner_probe import FixtureServer, VALUES, doctor, probe


class RunnerProbeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='yap-test-')
        self.addCleanup(self.temp.cleanup)

    def driver(self):
        return HarnessDriver(self.temp.name, 'http://127.0.0.1:12345')

    def test_external_endpoints_and_credentials_rejected(self):
        for endpoint in ('https://example.com', 'ws://example.com/devtools',
                         'http://user:password@localhost:9222', 'http://127.0.0.1:9222?token=secret'):
            with self.subTest(endpoint=endpoint), self.assertRaisesRegex(ProbeError, 'local_cdp'):
                local_endpoint(endpoint)
        self.assertEqual(local_endpoint('http://127.0.0.1:9222'), 'http://127.0.0.1:9222')

    def test_environment_isolates_cloud_helpers_recording_and_telemetry(self):
        with patch.dict(os.environ, {'BU_BROWSER_ID': 'cloud-id', 'BU_CDP_WS': 'wss://remote',
                                    'BH_AGENT_WORKSPACE': '/existing/helpers', 'BH_TELEMETRY': '1',
                                    'BH_RUNTIME_DIR_SHARED': '1', 'BROWSER_USE_API_KEY': 'secret'}):
            env = isolated_environment(self.temp.name)
        self.assertEqual(env['BU_BROWSER_ID'], '')
        self.assertEqual(env['BU_CDP_WS'], '')
        self.assertEqual(env['BH_TELEMETRY'], '0')
        self.assertNotIn('BROWSER_USE_API_KEY', env)
        self.assertNotIn('BH_RUNTIME_DIR_SHARED', env)
        self.assertEqual(Path(env['BH_AGENT_WORKSPACE']).parent, Path(self.temp.name).resolve())

    def test_external_form_origin_rejected(self):
        with self.assertRaisesRegex(ProbeError, 'fictional_loopback'):
            HarnessDriver(self.temp.name, 'https://employer.example.test')

    def test_missing_session_never_dispatches(self):
        driver = self.driver()
        with patch.object(driver, 'rpc') as rpc, self.assertRaisesRegex(ProbeError, 'explicit_session'):
            driver.cdp('Input.insertText', text='fictional')
        rpc.assert_not_called()

    def test_expired_deadline_revokes_and_prevents_later_dispatch(self):
        driver = self.driver(); driver.deadline = time.monotonic() - 1
        with patch.object(driver, 'rpc') as rpc:
            with self.assertRaisesRegex(ProbeError, 'deadline_exhausted'):
                driver.cdp('Input.insertText', 'fixture-session', text='fictional')
            driver.deadline = time.monotonic() + 30
            with self.assertRaisesRegex(ProbeError, 'dispatch_revoked'):
                driver.cdp('Input.insertText', 'fixture-session', text='fictional')
        rpc.assert_not_called()

    def test_real_hanging_caller_is_killed_and_dispatch_revoked(self):
        driver = self.driver()
        with patch('yapply_execution.harness_driver.IPC_PROGRAM', 'import time; time.sleep(60)'):
            started = time.monotonic()
            with self.assertRaisesRegex(ProbeError, 'ipc_caller_timeout'):
                driver.cdp('Runtime.evaluate', 'fixture-session', timeout=.1, expression='fictional')
            self.assertLess(time.monotonic() - started, 2)
        self.assertTrue(driver.revoked)

    def test_caller_gets_remaining_budget_and_explicit_session(self):
        driver = self.driver(); driver.deadline = time.monotonic() + .2
        with patch.object(driver, 'rpc', return_value={'result': {}}) as rpc:
            driver.cdp('Input.insertText', 'bound-session', text='fictional')
        self.assertEqual(rpc.call_args.args[0]['session_id'], 'bound-session')
        self.assertLessEqual(rpc.call_args.kwargs['timeout'], .2)

    def test_cleanup_closes_only_owned_tabs_and_owned_daemon(self):
        driver = self.driver(); driver.targets = {'owned-one', 'owned-two'}
        process = driver.daemon = Mock(); process.poll.side_effect = [None, None, 0]
        requests = []
        def respond(request, timeout):
            self.assertTrue(driver.revoked)
            requests.append(request)
            return {'result': {'success': True}, 'ok': True}
        with patch.object(driver, 'rpc', side_effect=respond):
            result = driver.close()
        self.assertTrue(all(result.values()))
        self.assertEqual({r['params']['targetId'] for r in requests if 'method' in r}, driver.targets)
        self.assertFalse(any(r.get('method') == 'Browser.close' for r in requests))
        process.terminate.assert_called_once()

    def test_disconnected_cleanup_cannot_claim_pending_writes_stopped(self):
        driver = self.driver(); driver.targets = {'owned'}
        driver.daemon = Mock(); driver.daemon.poll.return_value = 1
        result = driver.close()
        self.assertFalse(result['owned_targets_closed'])
        self.assertTrue(result['owned_daemon_stopped'])

    def test_connection_error_revokes_instead_of_retargeting_or_retrying(self):
        driver = self.driver()
        with patch.object(driver, 'rpc', side_effect=ProbeError('cdp_request_failed')) as rpc:
            with self.assertRaisesRegex(ProbeError, 'cdp_request_failed'):
                driver.cdp('Input.insertText', 'stale-session', text='fictional')
        self.assertEqual(rpc.call_count, 1)
        self.assertTrue(driver.revoked)

    def test_environment_block_cannot_report_browser_pass(self):
        with patch('yapply_execution.runner_probe.installed_version', return_value=HARNESS_VERSION), \
             patch('socket.socket', side_effect=PermissionError('sandbox')):
            result = probe()
        self.assertEqual(result['acceptance'], 'blocked')
        self.assertEqual(set(result['capabilities'].values()), {'not_tested'})
        self.assertFalse(result['live_applications_enabled'])

    def test_receipt_requires_server_uploaded_bytes_values_and_blur(self):
        fixture = FixtureServer()
        payload = {'values': VALUES, 'events': {'blur': 2}}
        self.assertIsNone(fixture.submit('success', payload))
        self.assertFalse(fixture.accept_upload('success', 'resume', b'wrong attachment'))
        for key in ('resume', 'cover'):
            self.assertTrue(fixture.accept_upload('success', key, fixture.pdf))
        self.assertIsNone(fixture.submit('success', dict(payload, events={'blur': 0})))
        self.assertIsNone(fixture.submit('success', dict(payload, values=dict(VALUES, name='Wrong person'))))
        self.assertIsNotNone(fixture.submit('success', payload))
        self.assertIsNone(fixture.submit('success', payload))
        self.assertEqual(len(fixture.receipts), 1)

    def test_upload_failure_and_unknown_form_never_get_receipts(self):
        fixture = FixtureServer()
        self.assertFalse(fixture.accept_upload('upload-failure', 'resume', fixture.pdf))
        self.assertIsNone(fixture.submit('unknown', {'values': VALUES, 'events': {'blur': 2}}))

    def test_report_contains_no_answer_text(self):
        with patch('yapply_execution.runner_probe.installed_version', return_value=None):
            output = json.dumps(doctor())
        for value in (VALUES['name'], VALUES['essay']):
            self.assertNotIn(value, output)

    def test_cli_refuses_report_overwrite_before_work(self):
        target = Path(self.temp.name) / 'existing.json'; target.write_text('keep')
        command = Path(__file__).resolve().parents[1] / 'scripts/application_runner.py'
        result = subprocess.run([sys.executable, str(command), 'probe', '--report', str(target)], capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(target.read_text(), 'keep')


if __name__ == '__main__':
    unittest.main()
