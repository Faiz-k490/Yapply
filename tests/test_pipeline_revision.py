"""Regression tests for the failures observed in real application sessions."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import test_application_supervisor as fixtures
from application_supervisor import Supervisor, sha
from yapply_execution.profile_answers import ProfileAnswers
from yapply_execution.answer_resolver import semantic_key, resolve, read_answers
from yapply_execution.common import ExecutionError
from yapply_execution.packet import seal
from migrate_workspace import migrate


class RevisionTests(unittest.TestCase):
    setUp = fixtures.PilotTests.setUp
    save_policy = fixtures.PilotTests.save_policy
    review_payload = fixtures.PilotTests.review_payload
    review = fixtures.PilotTests.review

    def block(self, **changes):
        payload = dict(kind='needs_login', reason='Observed sign-in', evidence=str(self.evidence), needs_user=True)
        payload.update(changes)
        return self.s.change('one', 'block', payload)

    def test_default_pause_and_owner_are_required(self):
        fresh = Path(self.temp.name) / 'fresh'
        s = Supervisor(fresh, 'fresh')
        s.init({'applications': self.apps})
        with self.assertRaisesRegex(ValueError, 'applications_paused'): s.change('one', 'select', {})
        s.enable({'source': 'Explicit synthetic fixture', 'explicit_resume': True})
        with self.assertRaisesRegex(ValueError, 'owner_identity_required'): s.change('one', 'select', {})

    def test_two_runs_contend_for_workspace_lock(self):
        other = Supervisor(self.root, 'other', owner='different-owner')
        other.init({'applications': [dict(self.apps[0], slug='three', requisition='3', url='https://employer.example.test/jobs/3')]})
        def select(s, slug):
            try: s.change(slug, 'select', {}); return 'selected'
            except ValueError as exc: return str(exc)
        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(lambda pair: select(*pair), [(self.s, 'one'), (other, 'three')]))
        self.assertEqual(outcomes.count('selected'), 1)
        self.assertTrue(any('another_run_active' in x for x in outcomes))

    def test_active_json_cannot_unlock_database_owner(self):
        self.s.change('one', 'select', {})
        (self.base / 'active.json').write_text('null')
        intruder = Supervisor(self.root, 'test-pilot', owner='intruder')
        with self.assertRaisesRegex(ValueError, 'active_owner_required'): intruder.change('one', 'gate', {})
        self.assertTrue(self.s.change('one', 'gate', {})['allowed'])

    def test_crash_keeps_attempt_uncertain_and_never_issues_second_click(self):
        self.review(); attempt = self.s.change('one', 'attempt', {})
        new_host = Supervisor(self.root, 'test-pilot', owner='new-owner')
        new_host.pause('Fictional host crash')
        new_host.change('one', 'reconcile', {'reason': 'Inspected interrupted session', 'evidence': str(self.evidence)})
        self.assertEqual(new_host.status()['applications'][0]['state'], 'submission_outcome_uncertain')
        new_host.enable({'source': 'Explicit synthetic fixture', 'explicit_resume': True})
        with self.assertRaisesRegex(ValueError, 'already_processed'): new_host.change('one', 'resume', {})
        new_host.change('one', 'confirm', dict(attempt_id=attempt['attempt_id'], confirmation='Portal confirms submitted',
                                             url=self.apps[0]['url'], evidence=str(self.evidence)))
        self.assertEqual(new_host.status()['applications'][0]['state'], 'submission_confirmed')

    def test_pause_between_attempt_and_click_prevents_consumption(self):
        self.review(); attempt = self.s.change('one', 'attempt', {})
        self.s.pause('User paused')
        with self.assertRaisesRegex(ValueError, 'applications_paused'):
            self.s.change('one', 'consume', {'attempt_id': attempt['attempt_id']})
        self.assertNotIn('click_consumed_at', self.s.status()['applications'][0])

    def test_click_receipt_consumed_once_durably(self):
        self.review(); attempt = self.s.change('one', 'attempt', {})
        self.assertTrue(self.s.change('one', 'consume', {'attempt_id': attempt['attempt_id']})['allowed'])
        restarted = Supervisor(self.root, 'test-pilot', owner='fixture-owner')
        with self.assertRaisesRegex(ValueError, 'already_consumed'):
            restarted.change('one', 'consume', {'attempt_id': attempt['attempt_id']})

    def test_pause_blocks_filling_but_can_record_stop(self):
        self.s.change('one', 'select', {}); self.s.pause('User audit')
        with self.assertRaisesRegex(ValueError, 'applications_paused'): self.s.change('one', 'gate', {})
        self.block(); self.assertIsNone(self.s.status()['active'])

    def test_atomic_duplicate_guard_different_slug_same_role(self):
        self.review(); self.s.change('one', 'attempt', {}); self.block()
        other = Supervisor(self.root, 'other', owner='other')
        with self.assertRaisesRegex(ValueError, 'already_attempted'):
            other.init({'applications': [dict(self.apps[0], slug='alias', url=self.apps[0]['url'] + '?utm_source=board')]})

    def test_applied_tracker_blocks_changed_slug(self):
        p = self.root / 'applications/tracker.json'; p.parent.mkdir()
        p.write_text(json.dumps({'applications': {'historical': dict(self.apps[0], status='applied')}}))
        with self.assertRaisesRegex(ValueError, 'already_applied'): self.s.change('one', 'select', {})

    def test_legacy_uncertain_queue_cannot_be_retried_under_new_slug(self):
        p=self.base/'batches/old/queue.json';p.parent.mkdir(parents=True)
        p.write_text(json.dumps({'items':[{'id':'old','company':'Example','application_slug':'old-alias',
          'url':'https://board.example/123','employer_url':self.apps[0]['url'],'status':'submission_outcome_uncertain'}]}))
        restarted=Supervisor(self.root,'test-pilot',owner='fixture-owner')
        with self.assertRaisesRegex(ValueError,'already_attempted'):restarted.change('one','select',{})

    def test_cover_letter_required_unless_absence_evidenced(self):
        self.s.change('one', 'select', {})
        payload = self.review_payload(); payload['observed_filenames'] = [self.resume.name]
        with self.assertRaisesRegex(ValueError, 'cover_letter_upload_required'): self.s.change('one', 'review', payload)
        payload['cover_letter_field'] = 'absent'
        with self.assertRaises(KeyError): self.s.change('one', 'review', payload)
        payload['cover_letter_absence_evidence'] = str(self.evidence)
        self.s.change('one', 'review', payload)
        self.cover.write_bytes(b'letter changed after review')
        with self.assertRaisesRegex(ValueError, 'document_changed'): self.s.change('one', 'attempt', {})

    def test_generic_master_and_changed_posting_rejected(self):
        self.policy['master_resume_pdf'] = {'sha256': sha(self.resume)}; self.save_policy()
        self.s.change('one', 'select', {})
        with self.assertRaisesRegex(ValueError, 'generic_master'): self.s.change('one', 'review', self.review_payload())
        self.policy.pop('master_resume_pdf'); self.save_policy()
        self.s.change('one', 'review', self.review_payload())
        self.posting.write_text('Different requisition content')
        with self.assertRaisesRegex(ValueError, 'document_changed'): self.s.change('one', 'attempt', {})

    def test_forged_empty_tailoring_review_is_not_a_packet(self):
        packet = Path(self.packets['one']); raw = json.loads(packet.read_text()); raw['review']['claims_supported'] = False
        packet.write_text(json.dumps(raw)); self.s.change('one', 'select', {})
        with self.assertRaisesRegex(ValueError, 'tailoring_review_required'): self.s.change('one', 'review', self.review_payload())

    def test_blocker_history_needs_and_nonvacuous_report(self):
        self.s.change('one', 'select', {}); self.block(kind='email_code')
        self.assertTrue(self.s.needs()['email_code'][0]['immediate'])
        with self.assertRaisesRegex(ValueError, 'handoff_resolution_required'): self.s.change('one', 'resume', {})
        self.s.change('one', 'resume', {'resolution': 'Code entered in fictional portal'})
        self.assertNotIn('blocker', self.s.status()['applications'][0])
        self.assertEqual(len(self.s.status()['applications'][0]['resolved_blockers']), 1)
        self.assertFalse(self.s.report()['acceptance']['volume_met'])

    def test_budget_survives_block_and_resume(self):
        self.s.change('one', 'select', {}); self.s.change('one', 'gate', {'tool_calls': 40})
        with self.assertRaisesRegex(ValueError, 'budget_exhausted'): self.s.change('one', 'gate', {})
        self.block(kind='budget', needs_user=False)
        with self.assertRaisesRegex(ValueError, 'budget_exhausted'): self.s.change('one', 'resume', {})

    def test_metrics_do_not_call_external_wait_browser_time(self):
        self.s.change('one', 'select', {})
        with self.s.transaction() as (_, data):
            data['applications'][0]['started_at'] = (datetime.now(timezone.utc)-timedelta(seconds=120)).isoformat()
            data['applications'][0]['interval_started_at'] = (datetime.now(timezone.utc)-timedelta(seconds=5)).isoformat()
        self.block(); row = self.s.report()['applications'][0]
        self.assertLess(row['browser_seconds'], 10); self.assertGreater(row['waiting_seconds'], 110)

    def test_queue_projection_clears_stale_reason_and_replays(self):
        queue = self.root / 'queue.json'; queue.write_text(json.dumps({'items': [{'id': 'job-1', 'reason': 'cannot advance', 'status': 'blocked'}]}))
        with self.s.transaction() as (_, data): data['applications'][0]['source_queue'] = {'path': 'queue.json', 'id': 'job-1'}
        self.review(); attempt = self.s.change('one', 'attempt', {})
        self.s.change('one', 'confirm', dict(attempt_id=attempt['attempt_id'], confirmation='Submitted', url=self.apps[0]['url'], evidence=str(self.evidence)))
        self.s.sync(); self.s.sync(); row = json.loads(queue.read_text())['items'][0]
        self.assertEqual(row['status'], 'submission_confirmed'); self.assertNotIn('reason', row)
        self.assertEqual(len(row['resolved_blockers']), 1)

    def test_authoritative_past_events_and_exclusions(self):
        self.policy['past_events_record_authoritative'] = True; self.save_policy()
        r = ProfileAnswers(self.root)
        for label in ('Have you signed a non-compete agreement?', 'Have you ever been debarred?', 'Have you ever worked for the government?'):
            self.assertEqual(r.resolve(dict(label=label, kind='select', options=['Yes','No']), 'one','Example')['value'], 'No')
        for label in ('Has a family member worked for the government?', 'Have you ever been convicted?', 'Do you consent to a background check?', 'Will you be available full time?'):
            self.assertIsNone(r.resolve(dict(label=label, kind='select', options=['Yes','No']), 'one','Example'))

    def test_previously_applied_unknown_is_not_no(self):
        r = ProfileAnswers(self.root); q = dict(label='Have you previously applied to Example?',kind='select',options=['Yes','No'])
        self.assertIsNone(r.resolve(q,'one','Example'))
        path = self.root / '.yapply/tracker.json';path.write_text(json.dumps({'applications':[dict(slug='past',company='Example',status='applied')]}))
        self.assertEqual(r.resolve(q,'one','Example')['value'],'Yes')

    def test_snapshot_and_explicit_answer_scope(self):
        r = ProfileAnswers(self.root); snapshot = r.compile()
        ProfileAnswers(self.root, snapshot['path'])
        with self.assertRaisesRegex(ExecutionError, 'scope_semantics'): r.save_answer({'value':'No'})
        r.save_answer(dict(key='sponsorship.future',question='Will you require sponsorship in the future?',kind='select',value='Yes',
                           scope='global',source='Fictional direct user response',provenance_kind='user_confirmed',confirmed_at='2026-10-23T10:00:00Z',constraints={'jurisdiction':'US'}))
        with self.assertRaisesRegex(ExecutionError, 'snapshot_stale'): ProfileAnswers.validate_snapshot(snapshot['path'])
        snapshot = r.compile()
        self.master.write_text('{}')
        with self.assertRaisesRegex(ExecutionError, 'snapshot_stale'): ProfileAnswers.validate_snapshot(snapshot['path'])

    def test_promotions_keep_original_provenance_and_restricted_context(self):
        d = self.base/'answers/doordash-profile-reuse-20261021'; d.mkdir()
        (d/'sponsorship.future.json').write_text(json.dumps(dict(key='sponsorship.future',question='Will you require sponsorship in the future?',scope='application:old',kind='select',value='Yes',source='Prepared interpretation for packet review')))
        migrate(self.root, True); self.assertEqual(migrate(self.root, True)['changed'], [])
        q = dict(label='Will you now or in the future require sponsorship?',kind='select',options=['Yes','No'],context={'jurisdiction':'US','employment_context':'internship'})
        value, source = resolve(q, read_answers(self.root,'new','New'), 'new')
        self.assertEqual(value, 'Yes'); self.assertEqual(source['provenance_kind'], 'derived_logical_or')
        self.assertIsNone(resolve(dict(q,context={'jurisdiction':'UK','employment_context':'internship'}),read_answers(self.root,'new','New'),'new'))

    def test_question_families_keep_different_meanings_separate(self):
        expected = {'Are you legally authorized to work in the United States?':'work_authorization.us',
                    'Will you now require sponsorship?':'sponsorship.now',
                    'Will you require sponsorship in the future?':'sponsorship.future',
                    'Will you now or in the future require sponsorship?':'sponsorship.now_or_future',
                    'Have you completed at least one internship?':'prior_internship',
                    'Are you available full time for summer 2027?':'availability.summer_2027_window'}
        for label, key in expected.items(): self.assertEqual(semantic_key(label), key)
        for label in ('Do you require sponsorship?', 'Do you have unrestricted work authorization?',
                      'Are you a US person for export control?', 'What exact start date are you available in summer 2027?',
                      'Will you not require sponsorship now or in the future?'):
            self.assertIsNone(semantic_key(label))

    def test_answer_edit_after_review_invalidates_attempt(self):
        self.review()
        ProfileAnswers(self.root).save_answer(dict(key='employment.non_compete',question='Have you signed a non-compete agreement?',
            kind='select',value='No',scope='global',source='Fictional direct answer',provenance_kind='user_confirmed',confirmed_at='2026-10-23T12:00:00Z'))
        with self.assertRaisesRegex(ValueError, 'answer_snapshot_stale'): self.s.change('one','attempt',{})

    def test_default_resume_left_alongside_tailored_resume_is_rejected(self):
        self.s.change('one','select',{});payload=self.review_payload()
        payload['observed_filenames'].append('simplify-default.pdf')
        with self.assertRaisesRegex(ValueError,'unreplaced_attachment'):self.s.change('one','review',payload)

    def test_page_resolution_audits_wrong_filled_identity_and_radios(self):
        p={'url':'https://employer.example.test','fields':[dict(selector='#name',label='Full Name',group='',type='text',value='Wrong',required=True),
           dict(selector='#email',label='Email',group='',type='email',value='wrong@example.test',required=True)]}
        result=ProfileAnswers(self.root).resolve_page(p,'one','Example')
        self.assertEqual([x['value'] for x in result['answers']],['Example Candidate','candidate@example.test'])

    def test_country_and_state_reuse_profile_codes_without_new_questions(self):
        path=self.root/'.yapply/profile.json';raw=json.loads(path.read_text());raw['identity']['address'].update(country='US',state='AL');path.write_text(json.dumps(raw))
        r=ProfileAnswers(self.root)
        page={'url':'https://employer.example.test','fields':[
          dict(selector='#country',label='Country',group='',type='select-one',value='',required=True,options=[{'label':'United States','value':'US'}]),
          dict(selector='#state',label='State',group='',type='select-one',value='',required=True,options=[{'label':'Alabama','value':'AL'}])]}
        result=r.resolve_page(page,'one','Example')
        self.assertEqual([x['value'] for x in result['answers']],['United States','Alabama']);self.assertEqual(result['unresolved'],[])

    def test_availability_window_does_not_invent_exact_dates(self):
        r=ProfileAnswers(self.root)
        r.save_answer(dict(key='availability.summer_2027_window',question='Availability for summer 2027',kind='text',
          value='May–August 2027; available full-time for 12 weeks. Exact start and end dates not specified.',
          scope='global',source='Fictional user answer',provenance_kind='user_confirmed',confirmed_at='2026-10-23T12:00:00Z',constraints={'period':'summer_2027'}))
        q=dict(label='Are you available full-time for 12 weeks in summer 2027?',kind='select',options=['Yes','No'],context={'period':'summer_2027'})
        self.assertEqual(r.resolve(q,'one','Example')['value'],'Yes')
        q['label']='Are you available from June 17 to August 30 in summer 2027?'
        with self.assertRaisesRegex(ExecutionError,'availability_window'):r.resolve(q,'one','Example')


if __name__ == '__main__': unittest.main()
