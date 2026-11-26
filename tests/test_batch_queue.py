import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import batch_queue as b


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        b.worker.yapply.initialize(self.root)
        self.q = b.BatchQueue(self.root, 'test-batch')
        self.entries = []
        for n in range(4):
            slug = f'job-{n}'
            pdf = self.root / f'{slug}.pdf'
            pdf.write_bytes(f'fixture resume {n}'.encode())
            self.entries.append({'slug': slug, 'url': f'https://example.test/{slug}',
                                 'company': 'Example', 'role': f'Intern {n}', 'requisition_id': slug,
                                 'documents': {'resume': str(pdf)}})
        self.tracker = self.root / '.yapply/tracker.json'
        self.tracker.write_text(json.dumps({'applications': [{'slug': e['slug'], 'status': 'ready'} for e in self.entries]}))
        self.manifest = {'schema_version': 1, 'batch': 'test-batch', 'pilot_limit': 3, 'entries': self.entries}
        self.q.import_manifest(self.manifest)

    def tearDown(self):
        self.q.close()
        self.tmp.cleanup()

    def plan(self, n=0):
        e = self.entries[n]
        plan = {'schema_version': 1, 'slug': e['slug'], 'url': e['url'], 'fields': [
            {'label': 'Name', 'kind': 'text', 'value': 'Fixture Person', 'source': 'profile.identity.name'},
            {'label': 'Resume', 'kind': 'file', 'path': e['documents']['resume'], 'source': 'prepared resume'}]}
        p = self.root / f'plan-{n}.json'
        p.write_text(json.dumps(plan))
        return p

    def test_import_is_idempotent_and_preserves_progress(self):
        self.q.attach_plan('job-0', self.plan())
        self.q.save('job-0', 'ready_for_review', {'verified': 2})
        self.q.import_manifest(self.manifest)
        self.assertEqual(self.q.item('job-0')['state'], 'ready_for_review')
        altered = copy.deepcopy(self.manifest)
        altered['entries'][0]['url'] += '/changed'
        with self.assertRaisesRegex(b.worker.WorkerError, 'Batch changed'):
            self.q.import_manifest(altered)

    def test_legacy_applied_record_excludes_before_any_browser_use(self):
        p = self.root / 'applications/tracker.json'
        p.parent.mkdir()
        p.write_text(json.dumps({'applications': {e['slug']: {'status': 'applied' if n == 0 else 'prepared'}
                                                for n, e in enumerate(self.entries)}}))
        self.assertEqual(self.q.next_item()['application']['slug'], 'job-1')
        self.assertEqual(self.q.item('job-0')['state'], 'excluded')

    def test_changed_pdf_is_excluded(self):
        Path(self.entries[0]['documents']['resume']).write_bytes(b'changed')
        self.assertEqual(self.q.next_item()['application']['slug'], 'job-1')
        self.assertEqual(json.loads(self.q.item('job-0')['report'])['reason'], 'document_changed')

    def test_plan_cannot_use_other_jobs_document_or_destination(self):
        p = self.plan()
        plan = json.loads(p.read_text())
        plan['fields'][1]['path'] = self.entries[1]['documents']['resume']
        p.write_text(json.dumps(plan))
        with self.assertRaises(b.worker.WorkerError): self.q.attach_plan('job-0', p)
        plan['url'] = self.entries[1]['url']
        p.write_text(json.dumps(plan))
        with self.assertRaises(b.worker.WorkerError): self.q.attach_plan('job-0', p)

    def test_synthetic_answer_is_rejected(self):
        p = self.plan(); d = json.loads(p.read_text())
        d['fields'][0]['source'] = 'synthetic test value'
        p.write_text(json.dumps(d))
        with self.assertRaisesRegex(b.worker.WorkerError, 'Synthetic'):
            self.q.attach_plan('job-0', p)

    def test_completed_plan_is_not_automatically_requeued(self):
        p = self.plan(); self.q.attach_plan('job-0', p)
        self.q.save('job-0', 'ready_for_review', {})
        self.assertTrue(self.q.attach_plan('job-0', p)['unchanged'])
        self.assertEqual(self.q.item('job-0')['state'], 'ready_for_review')

    def test_batch_advances_without_user_prompts_and_stops_at_pilot_limit(self):
        for n in range(4): self.q.attach_plan(f'job-{n}', self.plan(n))
        def start(slug, **kw): return {'slug': slug, 'run_id': slug, 'state': 'launched'}
        def wait(run_id, seconds): return {'slug': run_id, 'run_id': run_id, 'state': 'ready_for_review', 'verified': 2}
        before = self.tracker.read_bytes()
        with mock.patch.object(self.q.adapter, 'start', side_effect=start) as launch, mock.patch.object(self.q.adapter, 'wait', side_effect=wait):
            out = self.q.run(5)
            self.assertEqual(len(out['results']), 3)
            self.assertEqual(launch.call_count, 3)
            self.assertEqual(self.q.next_item()['state'], 'pilot_limit_reached')
            self.q.run(5)
            self.assertEqual(launch.call_count, 3)
        self.assertEqual(before, self.tracker.read_bytes())

    def test_pending_receipt_is_reconciled_without_relaunch(self):
        self.q.attach_plan('job-0', self.plan())
        with mock.patch.object(self.q.adapter, 'start', return_value={'slug': 'job-0', 'run_id': 'receipt'}), mock.patch.object(self.q.adapter, 'wait', return_value={'state': 'running'}):
            self.q.run()
        with mock.patch.object(self.q.adapter, 'status', return_value={'state': 'ready_for_review'}), mock.patch.object(self.q.adapter, 'start') as launch:
            self.assertEqual(self.q.next_item()['application']['slug'], 'job-1')
            launch.assert_not_called()
        self.assertEqual(self.q.item('job-0')['state'], 'ready_for_review')

    def test_launch_receipt_loss_does_not_retry_automatically(self):
        self.q.save('job-0', 'running', {})
        self.q.next_item()
        self.assertEqual(self.q.item('job-0')['state'], 'interrupted')

    def test_external_plan_change_is_blocked(self):
        self.q.attach_plan('job-0', self.plan())
        plan = self.q.store.plan('job-0'); plan['fields'][0]['value'] = 'changed'
        self.q.store.enqueue(plan, replace=True)
        with mock.patch.object(self.q.adapter, 'start') as launch:
            self.q.run()
            launch.assert_not_called()
        self.assertEqual(self.q.item('job-0')['state'], 'blocked')

    def test_host_failure_stops_batch(self):
        for n in range(2): self.q.attach_plan(f'job-{n}', self.plan(n))
        with mock.patch.object(self.q.adapter, 'start', return_value={'slug': 'job-0', 'run_id': 'receipt'}) as launch, mock.patch.object(self.q.adapter, 'wait', return_value={'state': 'blocked', 'error': 'TargetClosedError'}):
            self.q.run()
            self.assertEqual(launch.call_count, 1)
        self.assertEqual(self.q.item('job-1')['state'], 'plan_ready')

    def test_process_lock_prevents_two_coordinators(self):
        other = b.BatchQueue(self.root, 'test-batch')
        try:
            with self.q.lock(), self.assertRaises(b.worker.WorkerError):
                with other.lock(): pass
        finally: other.close()

    def test_duplicate_manifest_import_rolls_back(self):
        other = b.BatchQueue(self.root, 'invalid-batch')
        manifest = copy.deepcopy(self.manifest); manifest['batch'] = 'invalid-batch'
        manifest['entries'].append(manifest['entries'][0])
        try:
            with self.assertRaises(b.worker.WorkerError): other.import_manifest(manifest)
            with self.assertRaises(b.worker.WorkerError): other.rows()
        finally: other.close()

    def test_account_context_does_not_expose_unexpected_secret_fields(self):
        (self.q.store.base / 'account.json').write_text(json.dumps({
            'email': 'fixture@example.test', 'source': 'user', 'password': 'private-fixture'}))
        result = self.q.next_item()
        self.assertEqual(result['account']['email'], 'fixture@example.test')
        self.assertNotIn('private-fixture', json.dumps(result))

    def test_parked_forms_exhaust_screening_budget_without_worker_attempts(self):
        for n in range(3): self.q.save(f'job-{n}', 'needs_input', {'reason': 'missing answer'})
        result = self.q.next_item()
        self.assertEqual(result['state'], 'needs_resolution')
        self.assertEqual(len(result['blockers']), 3)
        self.assertEqual(self.q.status()['attempted'], 0)

    def test_mapped_form_runs_before_uninspected_higher_ranked_form(self):
        self.q.attach_plan('job-2', self.plan(2))
        self.assertEqual(self.q.next_item()['application']['slug'], 'job-2')

    def test_manual_application_prevents_more_screening(self):
        self.q.save('job-0', 'manual_in_progress', {})
        self.assertEqual(self.q.next_item()['state'], 'waiting_for_manual_application')

    def test_reviewed_redirect_invalidates_old_mapping(self):
        self.q.attach_plan('job-0', self.plan())
        evidence = self.root / 'redirect.json'
        evidence.write_text('{"observation":"same requisition on final employer form"}')
        url = 'https://example.test/final/job-0'
        self.q.set_destination('job-0', url, evidence)
        row = self.q.item('job-0')
        self.assertEqual(row['state'], 'needs_mapping')
        self.assertIsNone(row['plan_hash'])
        with self.assertRaises(b.worker.WorkerError):
            self.q.attach_plan('job-0', self.plan(), replace=True)
        p = self.plan(); data = json.loads(p.read_text()); data['url'] = url
        p.write_text(json.dumps(data))
        self.assertEqual(self.q.attach_plan('job-0', p, replace=True)['state'], 'plan_ready')


if __name__ == '__main__': unittest.main()
