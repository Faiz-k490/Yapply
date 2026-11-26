"""Exercise real SQLite control and subprocess CLI boundaries, without employer traffic."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
import uuid
from unittest import mock

import test_execution_workflow as fixtures
import execution_control as control


class ControlTests(unittest.TestCase):
    checkpoint = fixtures.WorkflowTests.checkpoint
    plan = fixtures.WorkflowTests.plan

    def setUp(self):
        fixtures.WorkflowTests.setUp(self)
        self.c = control.Control(self.root)
        self.coordinator, self.thread = str(uuid.uuid4()), str(uuid.uuid4())
        self.c.bind(self.coordinator, self.thread, 'local', 'test-batch')

    def tearDown(self):
        self.c.close()
        fixtures.WorkflowTests.tearDown(self)

    def execute(self, mode='review'):
        self.c.set_paused(False, 'fixture user authorized job-0')
        d = self.c.request('execute', 'execute-1', ['job-0'], mode,
                           'fixture user authorized submission' if mode == 'submit' else None)
        self.c.accept(d['id'], self.thread)
        return d['id']

    def test_probe_roundtrip_runs_from_separate_process_without_application_writes(self):
        before = self.q.db.execute('SELECT slug,state,report FROM batch_items ORDER BY slug').fetchall()
        d = self.c.request('probe', 'probe-1')
        argv = [sys.executable, str(Path(control.__file__)), '--root', str(self.root),
                'probe', d['id'], '--worker-thread', self.thread]
        result = subprocess.run(argv, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)['result']['application_actions'], 0)
        self.assertEqual(self.c.get(d['id'])['state'], 'completed')
        # Duplicate delivery returns the same receipt, never repeats browser work.
        second = subprocess.run(argv, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(second.stdout)['result'], json.loads(result.stdout)['result'])
        self.assertEqual(before, self.q.db.execute('SELECT slug,state,report FROM batch_items ORDER BY slug').fetchall())
        self.assertTrue(self.c.binding()['paused'])

    def test_request_is_idempotent_and_conflicting_retry_rejected(self):
        d = self.c.request('probe', 'key')
        self.assertEqual(self.c.request('probe', 'key')['id'], d['id'])
        with self.assertRaisesRegex(control.worker.WorkerError, 'different command'):
            self.c.request('execute', 'key', ['job-0'])
        with self.assertRaisesRegex(control.worker.WorkerError, 'existing command'):
            self.c.request('probe', 'second-key')

    def test_paused_workspace_and_probe_cannot_fill_via_legacy_entrypoints(self):
        self.q.attach_plan('job-0', self.plan())
        for script, tail in [('application_worker.py', ['run', 'job-0']),
                             ('dots_adapter.py', ['start', 'job-0']),
                             ('batch_queue.py', ['--batch', 'test-batch', 'next'])]:
            result = subprocess.run([sys.executable, str(Path(control.__file__).parent / script),
                '--root', str(self.root), *tail], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn('Bound workspace', result.stderr)
        d = self.c.request('probe', 'probe')
        self.c.accept(d['id'], self.thread)
        with self.assertRaisesRegex(control.worker.WorkerError, 'Probe commands'):
            self.c.gate(d['id'], self.thread, 'job-0')

    def test_exact_worker_scope_and_submission_permission_enforced(self):
        command = self.execute()
        self.assertEqual(self.c.gate(command, self.thread, 'job-0')['state'], 'allowed')
        for thread, slug, submit in [(str(uuid.uuid4()), 'job-0', False),
                                     (self.thread, 'job-1', False), (self.thread, 'job-0', True)]:
            with self.assertRaises(control.worker.WorkerError):
                self.c.gate(command, thread, slug, submit)

    def test_scoped_command_resolves_parked_role_without_scanning_more(self):
        evidence = self.root / 'parked.json'; evidence.write_text('{}')
        for n in range(3):
            self.q.park(f'job-{n}', 'needs_input', 'Existing question', evidence)
        self.execute()
        self.q.command_scope = ['job-0']
        result = self.q.next_item()
        self.assertEqual(result['state'], 'inspect_application')
        self.assertEqual(result['application']['slug'], 'job-0')
        self.assertEqual(self.q.item('job-3')['state'], 'needs_mapping')

    def test_pause_stops_active_command_and_stale_lease_cannot_resume(self):
        command = self.execute()
        self.c.set_paused(True, 'user pause')
        with self.assertRaisesRegex(control.worker.WorkerError, 'paused'):
            self.c.gate(command, self.thread, 'job-0')
        self.assertEqual(self.c.gate(command, self.thread, 'job-0', record_only=True)['state'], 'allowed')
        with self.assertRaisesRegex(control.worker.WorkerError, 'active command'):
            self.c.set_paused(False, 'user resume')
        with self.c.db:
            self.c.db.execute('UPDATE commands SET heartbeat=0 WHERE id=?', (command,))
        self.assertEqual(self.c.get(command)['state'], 'outcome_uncertain')
        with self.assertRaises(control.worker.WorkerError):
            self.c.accept(command, self.thread)
        self.c.finish(command, self.thread, {'outcome': 'paused',
            'applications': [{'slug': 'job-0', 'outcome': 'paused'}]})
        self.c.set_paused(False, 'user resume after inspecting worker')

    def test_full_review_cannot_be_claimed_from_single_page_worker(self):
        command = self.execute()
        self.q.save('job-0', 'ready_for_review', {'verified': 7})
        result = {'outcome': 'ready_for_review',
                  'applications': [{'slug': 'job-0', 'outcome': 'ready_for_review'}]}
        with self.assertRaisesRegex(control.worker.WorkerError, 'full application'):
            self.c.finish(command, self.thread, result)
        self.q.workflow.save_checkpoint('job-0', self.checkpoint(stage='review', status='ready_for_review',
            blockers=[], resume_uploaded=True, required_questions_complete=True))
        self.assertEqual(self.c.finish(command, self.thread, result)['state'], 'completed')

    def test_bound_batch_passes_command_to_worker_and_rejects_missing_identity(self):
        command = self.execute()
        self.q.store.command_id, self.q.store.worker_thread = command, self.thread
        with self.assertRaisesRegex(control.worker.WorkerError, 'live identity'):
            self.q.attach_plan('job-0', self.plan())
        self.q.workflow.save_checkpoint('job-0', self.checkpoint())
        self.q.attach_plan('job-0', self.plan())
        with mock.patch.object(self.q.adapter, 'start', return_value={'slug': 'job-0', 'run_id': 'test'} ) as start, \
             mock.patch.object(self.q.adapter, 'wait', return_value={'state': 'ready_for_review', 'verified': 2}):
            self.q.run()
        self.assertEqual(start.call_args.kwargs['command_id'], command)
        self.assertEqual(start.call_args.kwargs['worker_thread'], self.thread)

    def test_pause_is_checked_between_browser_fields(self):
        import asyncio
        from test_application_worker import FakeBrowser
        command = self.execute()
        self.q.store.command_id, self.q.store.worker_thread = command, self.thread
        self.q.workflow.save_checkpoint('job-0', self.checkpoint())
        self.q.attach_plan('job-0', self.plan())
        self.q.save('job-0', 'running', {})
        plan = self.q.store.plan('job-0')
        browser = FakeBrowser([{'label': f['label'], 'kind': f['kind']} for f in plan['fields']])
        original = browser.apply
        async def pause_after_first(field):
            await original(field)
            self.c.set_paused(True, 'fixture pause after first action')
        browser.apply = pause_after_first
        result = asyncio.run(control.worker.fill(self.q.store, 'job-0', browser))
        self.assertEqual(result['actions'], 1)
        self.assertEqual(result['state'], 'blocked')
        self.assertIn('paused', result['error'])

    def test_wrong_requisition_rejected_without_changing_queue(self):
        checkpoint = self.checkpoint()
        checkpoint['identity']['requisition_id'] = 'job-1'
        with self.assertRaisesRegex(control.worker.WorkerError, 'Requisition'):
            self.q.workflow.save_checkpoint('job-0', checkpoint)
        self.assertIsNone(self.q.workflow.checkpoint('job-0'))
        self.assertEqual(self.q.item('job-0')['state'], 'needs_mapping')

    def test_submission_requires_review_and_confirmation_before_tracker_sync(self):
        evidence = self.root / 'submission.json'; evidence.write_text('{"portal":"fixture confirmation"}')
        attempt = {'state': 'submission_attempted', 'authorization': 'fixture user approval', 'evidence': str(evidence)}
        with self.assertRaisesRegex(control.worker.WorkerError, 'review'):
            self.q.workflow.record_submission('job-0', attempt)
        self.q.workflow.save_checkpoint('job-0', self.checkpoint(stage='review', status='ready_for_review',
            blockers=[], resume_uploaded=True, required_questions_complete=True))
        before = self.tracker.read_bytes()
        receipt = self.q.workflow.record_submission('job-0', attempt)
        self.assertEqual(self.q.next_item()['state'], 'submission_outcome_uncertain')
        with self.assertRaisesRegex(control.worker.WorkerError, 'checked before retry'):
            self.q.workflow.record_submission('job-0', attempt)
        with self.assertRaisesRegex(control.worker.WorkerError, 'confirmed'):
            self.q.workflow.sync_submission('job-0')
        self.assertEqual(before, self.tracker.read_bytes())
        result = dict(state='submission_confirmed', attempt_id=receipt['attempt_id'],
                      evidence=str(evidence), confirmation='Fixture reference TEST-123')
        self.q.workflow.record_submission('job-0', result)
        self.q.workflow.sync_submission('job-0')
        self.assertEqual(json.loads(self.tracker.read_text())['applications'][0]['status'], 'applied')
        with self.assertRaisesRegex(control.worker.WorkerError, 'Already confirmed'):
            self.q.workflow.record_submission('job-0', attempt)

    def test_uncertain_submission_cannot_reenter_filling_through_checkpoint(self):
        self.q.workflow.save_checkpoint('job-0', self.checkpoint(stage='review', status='ready_for_review',
            blockers=[], resume_uploaded=True, required_questions_complete=True))
        evidence = self.root / 'attempt.json'; evidence.write_text('{}')
        self.q.workflow.record_submission('job-0', dict(state='submission_attempted',
            authorization='fixture user approval', evidence=str(evidence)))
        with self.assertRaisesRegex(control.worker.WorkerError, 'Resolve current'):
            self.q.workflow.save_checkpoint('job-0', self.checkpoint())
        with self.assertRaisesRegex(control.worker.WorkerError, 'Resolve current'):
            self.q.attach_plan('job-0', self.plan())


if __name__ == '__main__':
    unittest.main()
