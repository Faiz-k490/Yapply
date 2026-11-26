"""Workflow regressions: no employer traffic and no claims about ATS compatibility."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

import test_batch_queue as fixtures
import batch_queue as b


class WorkflowTests(unittest.TestCase):
    setUp = fixtures.BatchTests.setUp
    tearDown = fixtures.BatchTests.tearDown
    plan = fixtures.BatchTests.plan

    def checkpoint(self, n=0, **overrides):
        evidence = self.root / f'evidence-{n}.json'
        evidence.write_text('{"observation":"information page in local fixture"}')
        data = {'stage': 'information', 'status': 'needs_input',
                'identity': {'company': 'Example', 'role': f'Intern {n}', 'requisition_id': f'job-{n}'},
                'url': self.entries[n]['url'], 'page': 'My Information (1 of 7)',
                'tab_id': 'fixture-tab', 'completed_fields': ['Name'],
                'resume_uploaded': False, 'required_questions_complete': False,
                'blockers': [{'kind': 'user_answer', 'detail': 'When can you start?',
                              'answer_ref': {'scope': 'global', 'key': 'availability.start'}}],
                'evidence': str(evidence)}
        data.update(overrides)
        return data

    def answer(self, **overrides):
        data = {'scope': 'global', 'key': 'availability.start', 'kind': 'text',
                'question': 'When can you start?', 'value': '2027-05-25',
                'source': 'user-confirmed fixture response'}
        data.update(overrides)
        return data

    def referenced_plan(self):
        path = self.plan()
        data = json.loads(path.read_text())
        data['fields'][0] = {'label': 'Start date', 'kind': 'text',
                             'answer_ref': {'scope': 'global', 'key': 'availability.start'}}
        path.write_text(json.dumps(data))
        return path

    def test_resume_survives_restart_and_does_not_screen_more_roles(self):
        self.q.workflow.save_checkpoint('job-0', self.checkpoint())
        self.q.close()
        self.q = b.BatchQueue(self.root, 'test-batch')
        result = self.q.next_item()
        self.assertEqual(result['slug'], 'job-0')
        self.assertEqual(result['state'], 'resume_application')
        self.assertEqual(result['checkpoint']['page'], 'My Information (1 of 7)')
        self.assertEqual(result['blockers'][0]['kind'], 'user_answer')
        self.assertEqual(self.q.item('job-1')['state'], 'needs_mapping')

    def test_answers_remove_repeated_question_but_do_not_claim_browser_completion(self):
        self.q.workflow.save_checkpoint('job-0', self.checkpoint())
        self.assertEqual(len(self.q.workflow.questions()['questions']), 1)
        receipt = self.q.workflow.save_answer(self.answer())
        self.assertNotIn('2027-05-25', json.dumps(receipt))
        result = self.q.next_item()
        self.assertEqual(result['blockers'], [])
        self.assertEqual(result['next_action'], 'inspect_saved_page_and_continue')
        self.assertFalse(result['checkpoint']['required_questions_complete'])
        self.assertFalse(result['checkpoint']['submitted'])
        self.assertEqual(self.q.workflow.questions()['questions'], [])

    def test_questions_are_consolidated_by_scope_not_just_label(self):
        self.q.workflow.save_checkpoint('job-0', self.checkpoint())
        self.q.workflow.release('job-0')
        self.q.workflow.save_checkpoint('job-1', self.checkpoint(1))
        questions = self.q.workflow.questions()['questions']
        self.assertEqual(len(questions), 1)
        self.assertEqual(questions[0]['applications'], ['job-0', 'job-1'])

    def test_site_and_account_blockers_do_not_become_user_questions(self):
        self.q.workflow.save_checkpoint('job-0', self.checkpoint(blockers=[
            {'kind': 'account_access', 'detail': 'Sign in with the existing account'},
            {'kind': 'browser_control', 'detail': 'Inspect the custom dropdown'}]))
        self.assertEqual(self.q.workflow.questions()['questions'], [])
        self.assertEqual(len(self.q.next_item()['blockers']), 2)

    def test_plan_uses_saved_answer_and_change_prevents_launch(self):
        self.q.workflow.save_answer(self.answer())
        path = self.referenced_plan()
        self.q.attach_plan('job-0', path)
        self.assertEqual(self.q.store.plan('job-0')['fields'][0]['value'], '2027-05-25')
        self.q.workflow.save_answer(self.answer(value='2027-06-02'), replace=True)
        with mock.patch.object(self.q.adapter, 'start') as launch:
            self.q.run()
            launch.assert_not_called()
        self.assertEqual(json.loads(self.q.item('job-0')['report'])['reason'], 'saved_answer_changed_rebuild_plan')
        self.q.attach_plan('job-0', path, replace=True)
        self.assertEqual(self.q.store.plan('job-0')['fields'][0]['value'], '2027-06-02')
        self.assertFalse(self.q.workflow.answers_changed('job-0'))

    def test_scope_cannot_leak_answer_to_different_application(self):
        self.q.workflow.save_answer(self.answer(scope='application:job-0'))
        path = self.referenced_plan()
        data = json.loads(path.read_text())
        data['fields'][0]['answer_ref']['scope'] = 'application:job-0'
        with self.assertRaisesRegex(b.worker.WorkerError, 'scope'):
            self.q.workflow.resolve_plan('job-1', data)
        data['fields'][0]['answer_ref']['scope'] = 'employer:Wrong Company'
        with self.assertRaisesRegex(b.worker.WorkerError, 'scope'):
            self.q.workflow.resolve_plan('job-0', data)

    def test_missing_answers_and_type_mismatches_do_not_generate_plans(self):
        with self.assertRaisesRegex(b.worker.WorkerError, 'not verified'):
            self.q.attach_plan('job-0', self.referenced_plan())
        self.q.workflow.save_answer(self.answer(kind='checkbox', value=True))
        with self.assertRaisesRegex(b.worker.WorkerError, 'kind'):
            self.q.attach_plan('job-0', self.referenced_plan())

    def test_synthetic_dates_credentials_and_implicit_answer_replacement_rejected(self):
        for answer in (self.answer(source='synthetic demo date'), self.answer(key='account.password'),
                       dict(self.answer(), password='private')):
            with self.assertRaises(b.worker.WorkerError):
                self.q.workflow.save_answer(answer)
        self.q.workflow.save_answer(self.answer())
        self.assertTrue(self.q.workflow.save_answer(self.answer())['unchanged'])
        with self.assertRaisesRegex(b.worker.WorkerError, 'replace'):
            self.q.workflow.save_answer(self.answer(value='2027-06-02'))

    def test_only_one_application_can_be_selected_across_batches(self):
        self.q.workflow.save_checkpoint('job-0', self.checkpoint())
        with self.assertRaisesRegex(b.worker.WorkerError, 'Another application'):
            self.q.workflow.save_checkpoint('job-1', self.checkpoint(1))
        self.assertIsNone(self.q.workflow.checkpoint('job-1'))
        other = b.BatchQueue(self.root, 'second-batch')
        try:
            manifest = copy.deepcopy(self.manifest); manifest['batch'] = 'second-batch'
            other.import_manifest(manifest)
            self.assertEqual(other.next_item()['state'], 'waiting_for_manual_application')
        finally:
            other.close()

    def test_selected_application_can_handoff_to_worker_and_return_to_supervisor(self):
        self.q.workflow.save_checkpoint('job-0', self.checkpoint())
        self.q.attach_plan('job-0', self.plan())
        self.assertEqual(self.q.next_item()['state'], 'plan_ready')
        with mock.patch.object(self.q.adapter, 'start', return_value={'slug': 'job-0', 'run_id': 'fixture'}), \
                mock.patch.object(self.q.adapter, 'wait', return_value={'state': 'ready_for_review', 'verified': 2}):
            result = self.q.run()
        self.assertEqual(len(result['results']), 1)
        self.assertEqual(self.q.next_item()['state'], 'resume_application')
        self.assertEqual(self.q.next_item()['worker_state'], 'ready_for_review')
        self.assertEqual(self.q.item('job-1')['state'], 'needs_mapping')

    def test_checkpoint_history_and_changed_evidence_are_detected(self):
        data = self.checkpoint()
        self.q.workflow.save_checkpoint('job-0', data)
        data['completed_fields'].append('Phone')
        self.q.workflow.save_checkpoint('job-0', data)
        self.assertEqual(self.q.db.execute('SELECT count(*) FROM checkpoint_history').fetchone()[0], 2)
        Path(data['evidence']).write_text('changed')
        self.assertIn('checkpoint_evidence_changed', [b['detail'] for b in self.q.next_item()['blockers']])

    def test_changed_resume_or_applied_tracker_blocks_resume(self):
        self.q.workflow.save_checkpoint('job-0', self.checkpoint())
        Path(self.entries[0]['documents']['resume']).write_bytes(b'changed')
        self.assertIn('document_changed', [b['detail'] for b in self.q.next_item()['blockers']])
        self.tracker.write_text(json.dumps({'applications': [{'slug': 'job-0', 'status': 'applied'}]}))
        self.assertIn('tracker_requires_reconciliation:.yapply/tracker.json',
                      [b['detail'] for b in self.q.next_item()['blockers']])

    def test_review_state_cannot_mean_one_page_was_filled(self):
        with self.assertRaisesRegex(b.worker.WorkerError, 'review'):
            self.q.workflow.save_checkpoint('job-0', self.checkpoint(status='ready_for_review'))
        before = self.tracker.read_bytes()
        result = self.q.workflow.save_checkpoint('job-0', self.checkpoint(stage='review',
            status='ready_for_review', blockers=[], resume_uploaded=True, required_questions_complete=True))
        self.assertFalse(result['checkpoint']['submitted'])
        self.assertEqual(before, self.tracker.read_bytes())

    def test_page_plan_does_not_require_resume_on_information_page(self):
        self.q.workflow.save_checkpoint('job-0', self.checkpoint())
        path = self.plan()
        data = json.loads(path.read_text()); data['fields'] = data['fields'][:1]
        path.write_text(json.dumps(data))
        self.assertEqual(self.q.attach_plan('job-0', path)['state'], 'plan_ready')
        # Recording another page invalidates the old mapping and pins its URL.
        self.q.workflow.save_checkpoint('job-0', self.checkpoint(url=self.entries[0]['url'] + '/experience', stage='experience'))
        self.assertIsNone(self.q.item('job-0')['plan_hash'])
        with self.assertRaisesRegex(b.worker.WorkerError, 'destination'):
            self.q.attach_plan('job-0', path, replace=True)

    def test_changed_checkpoint_evidence_blocks_even_already_attached_plan(self):
        checkpoint = self.checkpoint()
        self.q.workflow.save_checkpoint('job-0', checkpoint)
        self.q.attach_plan('job-0', self.plan())
        Path(checkpoint['evidence']).write_text('different evidence')
        with mock.patch.object(self.q.adapter, 'start') as launch:
            self.q.run()
            launch.assert_not_called()
        self.assertEqual(self.q.item('job-0')['state'], 'blocked')

    def test_destination_change_requires_new_checkpoint(self):
        checkpoint = self.checkpoint()
        self.q.workflow.save_checkpoint('job-0', checkpoint)
        self.q.set_destination('job-0', self.entries[0]['url'] + '/apply', Path(checkpoint['evidence']))
        self.assertIn('destination_changed_record_checkpoint', [p['detail'] for p in self.q.next_item()['blockers']])
        with self.assertRaisesRegex(b.worker.WorkerError, 'fresh checkpoint'):
            self.q.attach_plan('job-0', self.plan())

    def test_worker_activity_prevents_claiming_another_manual_application(self):
        self.q.save('job-1', 'running', {})
        with self.assertRaisesRegex(b.worker.WorkerError, 'worker is active'):
            self.q.workflow.save_checkpoint('job-0', self.checkpoint())
        self.assertIsNone(self.q.workflow.focus())

    def test_legacy_database_migration_preserves_outcomes_and_worker_attempts(self):
        import sqlite3
        self.q.close()
        path = self.root / '.yapply/execution/worker.sqlite3'
        db = sqlite3.connect(path)
        db.executescript('''
            ALTER TABLE batch_items RENAME TO new_items;
            CREATE TABLE batch_items AS SELECT batch,slug,rank,spec,state,report,plan_hash,run_id,attempted FROM new_items;
            DROP TABLE new_items;
            UPDATE batch_items SET state='needs_input' WHERE slug='job-0';
            UPDATE batch_items SET attempted=1 WHERE slug='job-1';
        ''')
        db.close()
        self.q = b.BatchQueue(self.root, 'test-batch')
        self.assertEqual(self.q.status()['screened'], 2)
        self.assertEqual(self.q.status()['attempted'], 1)
        self.assertEqual(self.q.item('job-0')['state'], 'needs_input')

    def test_redirect_does_not_reset_screening_budget(self):
        for n in range(3):
            self.q.save(f'job-{n}', 'needs_input', {})
        data = self.checkpoint()
        self.q.set_destination('job-0', self.entries[0]['url'] + '/apply', Path(data['evidence']))
        self.assertEqual(self.q.status()['screened'], 3)
        # Re-inspecting an existing role is allowed, opening job-3 is not.
        self.assertEqual(self.q.next_item()['application']['slug'], 'job-0')
        self.q.save('job-0', 'needs_input', {})
        self.assertEqual(self.q.next_item()['state'], 'needs_resolution')

    def test_runtime_exclusions_also_stop_at_screening_budget(self):
        self.tracker.write_text(json.dumps({'applications': []}))
        self.assertEqual(self.q.next_item()['state'], 'needs_resolution')
        self.assertEqual(self.q.item('job-3')['state'], 'needs_mapping')

    def test_cli_roundtrip_in_separate_process(self):
        data = self.checkpoint()
        path = self.root / 'checkpoint.json'; path.write_text(json.dumps(data))
        command = [sys.executable, str(Path(b.__file__)), '--root', str(self.root), '--batch', 'test-batch']
        for args in (['checkpoint', 'job-0', str(path)], ['next'], ['questions'], ['release', 'job-0'], ['resume', 'job-0']):
            result = subprocess.run(command + args, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(json.loads(result.stdout).get('submits', False))


if __name__ == '__main__':
    unittest.main()
