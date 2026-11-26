"""Synthetic end-to-end protocol, ownership and signed webhook tests; no employer traffic."""
import asyncio
import base64
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
import unittest
import uuid
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import test_batch_queue as fixtures
if importlib.util.find_spec('mcp') is None:
    raise unittest.SkipTest('Optional MCP tests require requirements-mcp.txt')
import dot_connector as d
import mcp_events as e
import execution_control
from mcp import Client
from mcp.types import Request
from pydantic import TypeAdapter
from standardwebhooks import Webhook


class Receiver:
    def __init__(self):
        self.secret = 'whsec_' + base64.b64encode(secrets.token_bytes(32)).decode()
        self.url = 'https://callback.example/events'
        self.events = []
        self.status = 204

    def __call__(self, url, body, headers):
        data = Webhook(self.secret).verify(body.decode(), headers)
        assert 'X-MCP-Subscription-Id' in headers
        if data.get('type') == 'verification':
            return 200, json.dumps({'challenge': data['challenge']}).encode()
        self.events.append((data, headers))
        return self.status, b''

    def delivery(self):
        return {'mode': 'webhook', 'url': self.url, 'secret': self.secret}


class ConnectorTests(unittest.TestCase):
    def setUp(self):
        fixtures.BatchTests.setUp(self)
        d.Settings.initialize(self.root, ['test-batch'])
        self.s = d.Settings(self.root)
        self.connector = d.Connector(self.s)
        self.execution = str(uuid.uuid4())
        self.receiver = Receiver()
        self.connector.events.post = self.receiver

    def tearDown(self):
        fixtures.BatchTests.tearDown(self)

    def enqueue(self, key='request-1'):
        return self.connector.enqueue('test-batch', 'job-0', key, 'User requested this fixture review')['id']

    def checkpoint(self):
        return {'identity': {'company': 'Example', 'role': 'Intern 0', 'requisition_id': 'job-0'},
                'stage': 'questions', 'status': 'needs_input', 'url': 'https://example.test/job-0',
                'page': 'Screening questions', 'tab_id': 'fixture-tab', 'save_state': 'observed_only',
                'completed_fields': ['Name'], 'resume_uploaded': True, 'required_questions_complete': False,
                'blockers': [{'kind': 'user_answer', 'detail': 'Need start date',
                              'answer_ref': {'scope': 'global', 'key': 'availability.start'}}]}

    def test_real_sdk_protocol_tools_events_checkpoint_and_receipt(self):
        async def run():
            command = self.enqueue()
            tracker = self.tracker.read_bytes()
            async with Client(d.make_server(self.connector, dispatch=False)) as client:
                self.assertEqual(client.protocol_version, d.PROTOCOL)
                names = {tool.name for tool in (await client.list_tools()).tools}
                self.assertIn('yapply_get_document', names)
                definitions = await client.session.send_request(Request(method='events/list', params={}), TypeAdapter(dict))
                self.assertEqual(len(definitions['events']), 2)
                subscription = await client.session.send_request(Request[d.SubscribeParams, str](method='events/subscribe', params={
                    'name': e.NAMES[0], 'arguments': {'batch': 'test-batch', 'slug': 'job-0'},
                    'delivery': self.receiver.delivery()}), TypeAdapter(dict))
                self.assertTrue(subscription['id'].startswith('sub_'))
                self.assertTrue(self.connector.events.pump())
                event = self.receiver.events[-1][0]
                self.assertEqual(event['data']['command_id'], command)
                ack = await client.call_tool('yapply_acknowledge_event', {'event_id': event['eventId']})
                self.assertFalse(ack.is_error)
                selected = await client.call_tool('yapply_get_application', {'command_id': command})
                self.assertFalse(selected.is_error)
                doc = await client.call_tool('yapply_get_document', {'command_id': command, 'kind': 'resume'})
                self.assertEqual(base64.b64decode(doc.content[1].resource.blob), b'fixture resume 0')
                start = await client.call_tool('yapply_start_command', {'command_id': command, 'execution_id': self.execution})
                self.assertFalse(start.is_error)
                gate = await client.call_tool('yapply_execution_gate', {'command_id': command, 'execution_id': self.execution})
                self.assertFalse(gate.is_error)
                args = {'command_id': command, 'execution_id': self.execution, 'request_id': 'page-1', 'checkpoint': self.checkpoint(),
                        'observation': 'Fixture form shows uploaded filename; start date is empty.'}
                first = await client.call_tool('yapply_save_checkpoint', args)
                self.assertFalse(first.is_error, first)
                repeat = await client.call_tool('yapply_save_checkpoint', args)
                self.assertFalse(repeat.is_error)
                self.assertTrue(repeat.structured_content['unchanged'])
                finished = await client.call_tool('yapply_finish_command', {'command_id': command, 'execution_id': self.execution, 'outcome': 'needs_input'})
                self.assertFalse(finished.is_error, finished)
                self.assertEqual(finished.structured_content['state'], 'completed')
                self.assertEqual(self.tracker.read_bytes(), tracker)
        asyncio.run(run())

    def test_native_chat_and_mcp_share_execution_slot(self):
        with self.connector.control() as c:
            thread = str(uuid.uuid4())
            c.bind(str(uuid.uuid4()), thread, 'local', 'test-batch')
            c.set_paused(False, 'Fixture user requested review')
            command = self.enqueue()
            with self.assertRaisesRegex(d.WorkerError, 'existing command'):
                c.request('execute', 'native-key', ['job-1'])
            with self.assertRaisesRegex(d.WorkerError, 'different worker'):
                c.accept(command, thread)
            with self.assertRaisesRegex(d.WorkerError, 'MCP connection owns'):
                execution_control.enforce(self.root)
            self.connector.start(command, self.execution)
            c.set_paused(True, 'Fixture user pause')
            with self.assertRaisesRegex(d.WorkerError, 'paused'):
                self.connector.gate(command, self.execution)
            # A paused worker can still record the observation already in flight.
            self.connector.checkpoint(command, self.execution, 'paused-page', self.checkpoint(), 'Fixture page observation')

    def test_sdk_pause_finish_preserves_checkpoint_and_allows_local_resume(self):
        async def run():
            with self.connector.control() as c:
                c.bind(str(uuid.uuid4()), str(uuid.uuid4()), 'local', 'test-batch')
                c.set_paused(False, 'Fixture user requested review')
            command = self.enqueue()
            self.connector.start(command, self.execution)
            self.connector.checkpoint(command, self.execution, 'before-pause',
                                      self.checkpoint(), 'Fixture observed form before pause')
            tracker = self.tracker.read_bytes()
            with self.assertRaisesRegex(d.WorkerError, 'controller to be paused'):
                self.connector.finish(command, self.execution, 'paused')
            with self.connector.control() as c:
                c.set_paused(True, 'Fixture user requested pause')
            async with Client(d.make_server(self.connector, dispatch=False)) as client:
                args = {'command_id': command, 'execution_id': self.execution, 'outcome': 'paused'}
                result = await client.call_tool('yapply_finish_command', args)
                self.assertFalse(result.is_error, result)
                self.assertEqual(result.structured_content['result']['outcome'], 'paused')
                with self.connector.control() as c:
                    c.set_paused(False, 'Fixture user requested continue')
                repeated = await client.call_tool('yapply_finish_command', args)
                self.assertFalse(repeated.is_error, repeated)
            with self.connector.queue('test-batch') as (q, workflow):
                self.assertEqual(workflow.checkpoint('job-0')['status'], 'needs_input')
            self.assertEqual(self.tracker.read_bytes(), tracker)
            self.connector.release('test-batch', 'job-0')
            self.enqueue('after-pause')
        asyncio.run(run())

    def test_local_release_preserves_finished_checkpoint_and_rejects_active_command(self):
        command = self.enqueue()
        self.connector.start(command, self.execution)
        self.connector.checkpoint(command, self.execution, 'blocked-page', self.checkpoint(), 'Fixture missing date')
        with self.assertRaisesRegex(d.WorkerError, 'active command'):
            self.connector.release('test-batch', 'job-0')
        self.connector.finish(command, self.execution, 'needs_input')
        self.connector.release('test-batch', 'job-0')
        with self.connector.queue('test-batch') as (q, workflow):
            self.assertIsNone(workflow.focus())
            self.assertEqual(workflow.checkpoint('job-0')['status'], 'needs_input')

    def test_local_human_answer_ingress_does_not_require_worker_impersonation(self):
        command = self.enqueue()
        self.connector.start(command, self.execution)
        self.connector.checkpoint(command, self.execution, 'question', self.checkpoint(), 'Fixture missing start date')
        answer = {'scope': 'global', 'key': 'availability.start', 'kind': 'text',
                  'question': 'When can you start?', 'value': '2027-05-25', 'source': 'User confirmed fixture date'}
        result = self.connector.save_answer('test-batch', answer)
        self.assertNotIn(answer['value'], json.dumps(result))
        with self.connector.queue('test-batch') as (q, workflow):
            self.assertEqual(workflow.resume('job-0')['blockers'], [])
            self.assertFalse(workflow.checkpoint('job-0')['required_questions_complete'])
        with self.assertRaisesRegex(d.WorkerError, 'replacing'):
            self.connector.save_answer('test-batch', dict(answer, value='2027-06-01'), replace=True)

    def test_checkpoint_schema_advertises_actual_workflow_values(self):
        async def run():
            async with Client(d.make_server(self.connector, dispatch=False)) as client:
                tool = next(t for t in (await client.list_tools()).tools if t.name == 'yapply_save_checkpoint')
                schema = tool.input_schema
                checkpoint = schema['$defs']['BrowserCheckpoint']
                blocker = schema['$defs']['CheckpointBlocker']
                self.assertEqual(set(checkpoint['properties']['stage']['enum']), d.STAGES)
                self.assertEqual(set(checkpoint['properties']['status']['enum']), d.STATUSES)
                self.assertEqual(set(blocker['properties']['kind']['enum']), d.BLOCKER_KINDS)
                self.assertFalse(checkpoint['additionalProperties'])
        asyncio.run(run())

    def test_invalid_profile_stage_does_not_consume_evidence_request(self):
        command = self.enqueue()
        self.connector.start(command, self.execution)
        checkpoint = self.checkpoint()
        checkpoint.update(stage='profile', status='in_progress', blockers=[])
        evidence = self.s.base / 'evidence'
        before = set(evidence.glob('mcp-*.json'))
        with self.assertRaisesRegex(d.WorkerError, 'information'):
            self.connector.checkpoint(command, self.execution, 'profile-page', checkpoint, 'Fixture profile page')
        self.assertEqual(set(evidence.glob('mcp-*.json')), before)
        checkpoint['stage'] = 'information'
        result = self.connector.checkpoint(command, self.execution, 'profile-page', checkpoint, 'Fixture profile page')
        self.assertEqual(result['status'], 'in_progress')
        contract = self.connector.get_application(command)['checkpoint_contract']
        self.assertEqual(contract['profile_page_stage'], 'information')

    def test_missing_input_requires_a_specific_blocker_before_evidence(self):
        command = self.enqueue()
        self.connector.start(command, self.execution)
        checkpoint = self.checkpoint()
        checkpoint['blockers'] = []
        with self.assertRaisesRegex(d.WorkerError, 'concrete blocker'):
            self.connector.checkpoint(command, self.execution, 'needs-input', checkpoint, 'Fixture incomplete page')

    def test_stale_heartbeat_never_restarts_or_opens_next_job(self):
        command = self.enqueue()
        self.connector.start(command, self.execution)
        with self.connector.control() as c, c.db:
            c.db.execute('UPDATE commands SET heartbeat=0 WHERE id=?', (command,))
        with self.assertRaisesRegex(d.WorkerError, 'uncertain'):
            self.connector.start(command, self.execution)
        with self.assertRaises(d.WorkerError):
            self.connector.gate(command, self.execution)
        with self.assertRaisesRegex(d.WorkerError, 'existing command'):
            self.enqueue('another-request')

    def test_duplicate_event_cannot_start_two_browser_executions(self):
        command = self.enqueue()
        first = self.connector.start(command, self.execution)
        self.assertFalse(first['already_accepted'])
        self.assertTrue(self.connector.start(command, self.execution)['already_accepted'])
        with self.assertRaisesRegex(d.WorkerError, 'different MCP execution'):
            self.connector.start(command, str(uuid.uuid4()))
        with self.assertRaisesRegex(d.WorkerError, 'different MCP execution'):
            self.connector.gate(command, str(uuid.uuid4()))
        self.assertNotIn(self.execution, json.dumps(self.connector.list_commands()))

    def test_scope_pinned_document_and_request_reuse_fail_closed(self):
        command = self.enqueue()
        other_settings = copy.copy(self.s)
        other_settings.principal = 'another-owner'
        other = d.Connector(other_settings)
        with self.assertRaisesRegex(d.WorkerError, 'outside'):
            other.get_application(command)
        self.connector.start(command, self.execution)
        self.connector.checkpoint(command, self.execution, 'page', self.checkpoint(), 'Fixture observation')
        with self.assertRaisesRegex(d.WorkerError, 'different evidence'):
            self.connector.checkpoint(command, self.execution, 'page', self.checkpoint(), 'Changed observation')
        Path(self.entries[0]['documents']['resume']).write_bytes(b'changed')
        with self.assertRaisesRegex(d.WorkerError, 'document_changed'):
            self.connector.get_document(command, 'resume')
        with self.assertRaises(d.WorkerError):
            self.connector.gate(command, self.execution)

    def test_no_false_review_or_submission_claim(self):
        command = self.enqueue()
        self.connector.start(command, self.execution)
        with self.assertRaisesRegex(d.WorkerError, 'matching saved'):
            self.connector.finish(command, self.execution, 'ready_for_review')
        checkpoint = self.checkpoint(); checkpoint['status'] = 'ready_for_review'
        with self.assertRaisesRegex(d.WorkerError, 'review requires'):
            self.connector.checkpoint(command, self.execution, 'invalid', checkpoint, 'Fixture observation')
        with self.connector.control() as c, self.assertRaisesRegex(d.WorkerError, 'stops at review'):
            c.gate(command, self.connector.owner, 'job-0', submit=True)
        with self.assertRaisesRegex(d.WorkerError, 'stops at review'):
            self.connector.record_submission(command, self.execution, 'forbidden-submit',
                {'state': 'submission_attempted'}, 'Fixture submit button visible')

    def ready_submit(self):
        secondary = self.root / 'applications/tracker.json'
        secondary.parent.mkdir(exist_ok=True)
        secondary.write_text(json.dumps({'applications': {e['slug']: {'status': 'prepared'} for e in self.entries}}))
        review = self.enqueue()
        self.connector.start(review, self.execution)
        checkpoint = self.checkpoint()
        checkpoint.update(stage='review', status='ready_for_review', required_questions_complete=True, blockers=[])
        self.connector.checkpoint(review, self.execution, 'review', checkpoint, 'Fixture full review has no errors')
        self.connector.finish(review, self.execution, 'ready_for_review')
        command = self.connector.enqueue('test-batch', 'job-0', 'explicit-submit',
            'Fixture user confirmed this exact application submission', mode='submit')['id']
        self.connector.start(command, self.execution)
        return command

    def test_submission_sdk_receipts_retry_and_tracker_sync(self):
        async def run():
            command = self.ready_submit()
            before = self.tracker.read_bytes()
            async with Client(d.make_server(self.connector, dispatch=False)) as client:
                args = {'command_id': command, 'execution_id': self.execution, 'request_id': 'attempt',
                        'receipt': {'state': 'submission_attempted'}, 'observation': 'Fixture reviewed submit control'}
                first = await client.call_tool('yapply_record_submission', args)
                self.assertFalse(first.is_error, first)
                receipt = first.structured_content
                self.assertTrue(receipt['may_click_submit'])
                repeated = await client.call_tool('yapply_record_submission', args)
                self.assertFalse(repeated.structured_content['may_click_submit'])
                self.assertTrue(repeated.structured_content['unchanged'])
                self.assertEqual(receipt['attempt_id'], repeated.structured_content['attempt_id'])
                self.assertEqual(self.tracker.read_bytes(), before)
                with self.assertRaisesRegex(d.WorkerError, 'already recorded'):
                    self.connector.gate(command, self.execution)
                self.assertEqual(self.connector.gate(command, self.execution, 'observe')['intent'], 'observe')
                result = await client.call_tool('yapply_record_submission', {
                    **args, 'request_id': 'result', 'observation': 'Fixture portal shows confirmation TEST-123',
                    'receipt': {'state': 'submission_confirmed', 'attempt_id': receipt['attempt_id'],
                                'confirmation': 'Fixture portal confirmation TEST-123'}})
                self.assertFalse(result.is_error, result)
                finish_args = {'command_id': command, 'execution_id': self.execution, 'outcome': 'submission_confirmed'}
                finished = await client.call_tool('yapply_finish_command', finish_args)
                self.assertFalse(finished.is_error, finished)
                self.assertEqual(finished.structured_content['tracker_sync']['trackers_synced'], 2)
                self.assertEqual(json.loads(self.tracker.read_text())['applications'][0]['status'], 'applied')
                # Lost responses can be read back after completion, without another click.
                repeated = await client.call_tool('yapply_record_submission', args)
                self.assertFalse(repeated.is_error, repeated)
                self.assertFalse(repeated.structured_content['may_click_submit'])
                finished_again = await client.call_tool('yapply_finish_command', finish_args)
                self.assertFalse(finished_again.is_error, finished_again)
                with self.assertRaises(d.WorkerError):
                    self.connector.enqueue('test-batch', 'job-0', 'duplicate', 'Fixture requested duplicate', mode='submit')
        asyncio.run(run())

    def test_uncertain_submission_cannot_restart_or_finish_as_review(self):
        command = self.ready_submit()
        attempt = self.connector.record_submission(command, self.execution, 'attempt',
            {'state': 'submission_attempted'}, 'Fixture reviewed page')
        with self.assertRaisesRegex(d.WorkerError, 'Previous submission'):
            self.connector.record_submission(command, self.execution, 'second-attempt',
                {'state': 'submission_attempted'}, 'Fixture retry without reconciliation')
        with self.assertRaisesRegex(d.WorkerError, 'actual submission'):
            self.connector.finish(command, self.execution, 'ready_for_review')
        self.connector.record_submission(command, self.execution, 'uncertain',
            {'state': 'submission_outcome_uncertain', 'attempt_id': attempt['attempt_id']},
            'Fixture browser disconnected after click; no confirmation observed')
        self.connector.finish(command, self.execution, 'submission_outcome_uncertain')
        with self.assertRaisesRegex(d.WorkerError, 'existing submission'):
            self.connector.enqueue('test-batch', 'job-0', 'retry', 'Fixture retry requested', mode='submit')
        self.assertEqual(json.loads(self.tracker.read_text())['applications'][0]['status'], 'ready')

    def test_submission_requires_review_unchanged_documents_and_portal_evidence(self):
        with self.assertRaisesRegex(d.WorkerError, 'checkpoint'):
            self.connector.enqueue('test-batch', 'job-0', 'premature', 'Fixture authorization', mode='submit')
        command = self.ready_submit()
        with self.assertRaisesRegex(d.WorkerError, 'Invalid submission observation'):
            self.connector.record_submission(command, self.execution, 'no-portal-result',
                {'state': 'submission_confirmed', 'attempt_id': 'invented'}, 'Fixture click only')
        Path(self.entries[0]['documents']['resume']).write_bytes(b'changed after review')
        with self.assertRaisesRegex(d.WorkerError, 'evidence or document changes'):
            self.connector.record_submission(command, self.execution, 'stale-review',
                {'state': 'submission_attempted'}, 'Fixture reviewed page before document change')

    def test_mcp_request_key_cannot_escalate_review_to_submit(self):
        command = self.enqueue()
        with self.connector.control() as c, self.assertRaisesRegex(d.WorkerError, 'different command'):
            c.request_mcp(self.s.principal, 'test-batch', 'job-0', 'request-1',
                          'User requested this fixture review', mode='submit')

    def test_tracker_sync_failure_preserves_confirmation_and_retries_only_sync(self):
        command = self.ready_submit()
        attempt = self.connector.record_submission(command, self.execution, 'attempt',
            {'state': 'submission_attempted'}, 'Fixture reviewed page')
        self.connector.record_submission(command, self.execution, 'confirmed',
            {'state': 'submission_confirmed', 'attempt_id': attempt['attempt_id'], 'confirmation': 'Fixture receipt ABC'},
            'Fixture employer confirmation page')
        with mock.patch.object(d.Workflow, 'sync_submission', side_effect=OSError('fixture write failure')):
            failed_sync = self.connector.finish(command, self.execution, 'submission_confirmed')
        self.assertEqual(failed_sync['state'], 'completed')
        self.assertEqual(failed_sync['tracker_sync']['state'], 'needs_reconciliation')
        retried = self.connector.finish(command, self.execution, 'submission_confirmed')
        self.assertEqual(retried['tracker_sync']['trackers_synced'], 2)

    def test_event_restart_filter_retry_rotation_expiry_unsubscribe(self):
        ev = self.connector.events
        args = {'batch': 'test-batch', 'slug': 'job-0'}
        sub = ev.subscribe(e.NAMES[0], args, self.receiver.delivery())
        same = ev.subscribe(e.NAMES[0], dict(reversed(list(args.items()))), self.receiver.delivery())
        self.assertEqual(sub['id'], same['id'])
        command = self.enqueue()
        ev.emit(e.NAMES[0], {'batch': 'test-batch', 'slug': 'job-1', 'command_id': 'outside-filter'}, 'other')
        self.receiver.status = 503
        self.assertTrue(ev.pump())
        first = self.receiver.events[-1]
        with ev.db() as db:
            db.execute('UPDATE deliveries SET due=0')
        restarted = e.Events(self.s.base, self.s.principal, self.s.batches, self.receiver)
        self.receiver.status = 204
        self.assertTrue(restarted.pump())
        second = self.receiver.events[-1]
        self.assertEqual(first[0], second[0])
        self.assertEqual(first[1]['webhook-id'], second[1]['webhook-id'])
        self.assertFalse(restarted.pump())
        old_secret = self.receiver.secret
        self.receiver.secret = 'whsec_' + base64.b64encode(secrets.token_bytes(32)).decode()
        restarted.subscribe(e.NAMES[0], args, self.receiver.delivery())
        restarted.emit(e.NAMES[0], {'batch': 'test-batch', 'slug': 'job-0', 'command_id': command}, 'rotation')
        restarted.pump()
        data, headers = self.receiver.events[-1]
        Webhook(old_secret).verify(e.encoded(data), headers)
        restarted.unsubscribe(e.NAMES[0], args, {'mode': 'webhook', 'url': self.receiver.url})
        restarted.emit(e.NAMES[0], {'batch': 'test-batch', 'slug': 'job-0', 'command_id': command}, 'after-unsubscribe')
        self.assertFalse(restarted.pump())
        restarted.subscribe(e.NAMES[0], args, self.receiver.delivery(), ttl_ms=1)
        with mock.patch.object(e.time, 'time', return_value=time.time() + 10):
            self.assertFalse(restarted.pump())
        self.assertNotIn(self.receiver.secret, json.dumps(restarted.status()))

    def test_failed_verification_and_permanent_http_failures(self):
        ev = self.connector.events
        ev.post = lambda *a: (200, b'{"challenge":"wrong"}')
        with self.assertRaises(e.CallbackError):
            ev.subscribe(e.NAMES[0], {'batch': 'test-batch'}, self.receiver.delivery())
        self.assertEqual(ev.status()['subscriptions'], [])
        ev.post = self.receiver
        ev.subscribe(e.NAMES[0], {'batch': 'test-batch'}, self.receiver.delivery())
        self.enqueue()
        self.receiver.status = 413
        ev.pump()
        with ev.db() as db:
            db.execute('UPDATE deliveries SET due=0')
        self.assertFalse(ev.pump())
        self.assertEqual(ev.status()['deliveries'][0]['state'], 'failed')

    def test_public_only_callback_validation_and_pinned_tls(self):
        for url in ('http://example.com', 'https://u:p@example.com', 'https://example.com:8000', 'https://example.com/#fragment'):
            with self.assertRaises(e.CallbackError):
                e.public_target(url)
        for ip in ('127.0.0.1', '10.0.0.1', '169.254.169.254', '::1', '100.64.0.1', '::ffff:8.8.8.8'):
            with mock.patch.object(socket, 'getaddrinfo', return_value=[(2, 1, 6, '', (ip, 443))]):
                with self.assertRaises(e.CallbackError):
                    e.public_target('https://callback.example')
        with mock.patch.object(socket, 'getaddrinfo', return_value=[(2, 1, 6, '', ('8.8.8.8', 443)), (2, 1, 6, '', ('10.0.0.1', 443))]):
            with self.assertRaises(e.CallbackError):
                e.public_target('https://callback.example')
        connection = e.PinnedHTTPS('callback.example', '8.8.8.8')
        with mock.patch.object(socket, 'create_connection') as connect, mock.patch.object(connection._context, 'wrap_socket') as wrap:
            connection.connect()
            connect.assert_called_once_with(('8.8.8.8', 443), timeout=10)
            self.assertEqual(wrap.call_args.kwargs['server_hostname'], 'callback.example')

    def test_http_auth_applies_before_discovery_or_events(self):
        async def run():
            inner = mock.AsyncMock()
            app = d.BearerApp(inner, self.s.token)
            for headers in ([], [(b'authorization', b'Bearer wrong')],
                            [(b'authorization', ('Bearer ' + self.s.token).encode())] * 2):
                send = mock.AsyncMock()
                await app({'type': 'http', 'headers': headers}, mock.AsyncMock(), send)
                self.assertEqual(send.call_args_list[0].args[0]['status'], 401)
                inner.assert_not_called()
            await app({'type': 'http', 'headers': [(b'authorization', ('Bearer ' + self.s.token).encode())]}, mock.AsyncMock(), mock.AsyncMock())
            inner.assert_called_once()
        asyncio.run(run())

    def test_http_transport_serves_modern_discovery_and_tools(self):
        from starlette.testclient import TestClient
        server = d.make_server(self.connector, dispatch=False)
        app = d.BearerApp(server.streamable_http_app(stateless_http=True, json_response=True), self.s.token)
        headers = {'Authorization': 'Bearer ' + self.s.token, 'Accept': 'application/json, text/event-stream',
                   'Mcp-Protocol-Version': d.PROTOCOL, 'Mcp-Method': 'server/discover'}
        meta = {'io.modelcontextprotocol/protocolVersion': d.PROTOCOL,
                'io.modelcontextprotocol/clientCapabilities': {},
                'io.modelcontextprotocol/clientInfo': {'name': 'fixture-client', 'version': '1'}}
        request = {'jsonrpc': '2.0', 'id': 1, 'method': 'server/discover', 'params': {'_meta': meta}}
        with TestClient(app, base_url='http://127.0.0.1:8769') as client:
            self.assertEqual(client.post('/mcp', json=request).status_code, 401)
            response = client.post('/mcp', json=request, headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIn('events', response.json()['result']['capabilities'])
            request['method'] = 'tools/list'; headers['Mcp-Method'] = 'tools/list'
            response = client.post('/mcp', json=request, headers=headers)
            self.assertEqual(len(response.json()['result']['tools']), 10)

    def test_stdio_wire_discovery_does_not_leak_secret(self):
        request = {'jsonrpc': '2.0', 'id': 1, 'method': 'server/discover', 'params': {
            '_meta': {'io.modelcontextprotocol/protocolVersion': d.PROTOCOL, 'io.modelcontextprotocol/clientCapabilities': {},
                      'io.modelcontextprotocol/clientInfo': {'name': 'yapply-test', 'version': '1'}}}}
        result = subprocess.run([sys.executable, d.__file__, '--root', str(self.root), 'serve'],
                                input=json.dumps(request) + '\n', text=True, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        response = json.loads(result.stdout.strip())
        self.assertIn('events', response['result']['capabilities'])
        self.assertIn(d.PROTOCOL, response['result']['supportedVersions'])
        self.assertNotIn(self.s.token, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
