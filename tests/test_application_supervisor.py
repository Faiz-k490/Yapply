import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from application_supervisor import Supervisor, sha, same_destination
from yapply_execution.profile_answers import ProfileAnswers
from yapply_execution.common import ExecutionError
from yapply_execution.packet import seal


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.base = self.root / '.yapply/execution'
        (self.base / 'answers').mkdir(parents=True)
        self.master = self.root / 'master.json'
        self.master.write_text(json.dumps({'experience': ['Acme Labs', 'Alabama Materials Institute']}))
        (self.root / '.yapply/profile.json').write_text(json.dumps({'identity': {
            'name': 'Example Candidate', 'email': 'candidate@example.test',
            'address': {'street': '1 Example Street', 'postal_code': '12345'}}}))
        self.policy = dict(execution_strategy='legacy-assisted', master_profile='master.json', master_profile_sha256=sha(self.master),
                           employment_record_authoritative=True,
                           employment_registry=['Acme Labs', 'Alabama Materials Institute'])
        self.save_policy()
        self.evidence = self.root / 'review.txt'; self.evidence.write_text('Observed required values and uploaded resume')
        self.resume = self.root / 'resume.pdf'; self.resume.write_bytes(b'fictional fixture')
        self.s = Supervisor(self.root, 'test-pilot', owner='fixture-owner')
        self.s.enable({'source': 'Explicit synthetic fixture only', 'explicit_resume': True})
        self.apps = [dict(slug=slug, company='Example', role='Intern', requisition=slug,
                          url='https://employer.example.test/jobs/' + slug) for slug in ['one', 'two']]
        self.s.init(dict(authorization='Explicit fictional test authorization', applications=self.apps))

        self.cover = self.root / 'letter.pdf'; self.cover.write_bytes(b'fictional letter')
        self.posting = self.root / 'posting.txt'; self.posting.write_text('Example Intern')
        self.plan = self.root / 'plan.json'; self.plan.write_text('{"rationale":"Example intern work"}')
        self.packets = {}
        for item in self.apps:
            target = self.root / (item['slug'] + '-packet.json')
            seal(self.root, dict(item, documents={'resume': str(self.resume), 'cover_letter': str(self.cover)}, posting=str(self.posting)),
                 dict(identity_verified=True, claims_supported=True, resume_role_specific=True, letter_role_specific=True,
                      visual_review_passed=True, eligibility_verified=True, rationale='Example intern work',
                      master_profile='master.json', tailoring_plan=str(self.plan), claim_sources=[str(self.master)]), target)
            self.packets[item['slug']] = str(target)

    def review_payload(self, slug='one'):
        return dict(company='Example', requisition=slug, url=self.apps[0]['url'], required_complete=True,
                    values_verified=True, upload_verified=True, source_verified=True, evidence=str(self.evidence),
                    documents={'resume': str(self.resume), 'cover_letter': str(self.cover)},
                    observed_filenames=[self.resume.name, self.cover.name], cover_letter_field='present',
                    packet=self.packets[slug], answer_snapshot=ProfileAnswers(self.root).compile()['path'])

    def save_policy(self):
        (self.base / 'operating-policy.json').write_text(json.dumps(self.policy))

    def question(self, **changes):
        question = dict(label='Have you previously been employed by Example?',
                        key='employment.previous_employer', kind='select', options=['Yes', 'No'])
        question.update(changes); return question

    def test_greenhouse_legacy_redirect_is_scoped_to_exact_job(self):
        old = 'https://boards.greenhouse.io/cloudflare/jobs/8199958?gh_jid=8199958'
        new = 'https://job-boards.greenhouse.io/cloudflare/jobs/8199958'
        self.assertTrue(same_destination(old, new + '?gh_src=Simplify'))
        self.assertTrue(same_destination(old, new + '/confirmation', confirmation=True))
        for other in [new.replace('8199958', '123'), new.replace('cloudflare/', 'other/'),
                      new.replace('https:', 'http:'), new.replace('job-boards.', 'evil.'),
                      new + '/application']:
            self.assertFalse(same_destination(old, other))
        self.assertFalse(same_destination(old, new, confirmation=True))

    def test_employment_reuses_authoritative_record_with_provenance(self):
        result = ProfileAnswers(self.root).resolve(self.question(), 'one', 'Example')
        self.assertEqual(result['value'], 'No')
        self.assertEqual(result['source']['sha256'], sha(self.master))

    def test_same_host_does_not_authorize_another_job_or_origin(self):
        expected = self.apps[0]['url']
        self.assertTrue(same_destination(expected, expected + '?utm_source=fixture'))
        for actual in [self.apps[1]['url'], expected.replace('https:', 'http:'),
                       expected.replace('.test/', '.test:8443/'), expected + '#another-role',
                       'https://user:password@employer.example.test/jobs/one']:
            with self.subTest(actual=actual):
                self.assertFalse(same_destination(expected, actual))
        self.s.change('one', 'select', {})
        with self.assertRaisesRegex(ValueError, 'review_destination_mismatch'):
            self.s.change('one', 'review', dict(self.review_payload(), url=self.apps[1]['url']))

    def test_query_based_job_identity_survives_tracking_normalization(self):
        expected = 'https://careers.example.test/jobs?gh_jid=123'
        self.assertTrue(same_destination(expected, expected + '&utm_source=fixture'))
        for actual in ['https://careers.example.test/jobs?gh_jid=456',
                       'https://careers.example.test/jobs',
                       'https://careers.example.test/jobs?gh_jid=123&gh_jid=456']:
            self.assertFalse(same_destination(expected, actual))

    def test_confirmation_on_another_job_never_counts(self):
        self.review(); attempt = self.s.change('one', 'attempt', {})
        with self.assertRaisesRegex(ValueError, 'confirmation_destination_mismatch'):
            self.s.change('one', 'confirm', dict(attempt_id=attempt['attempt_id'],
                confirmation='Submitted', url=self.apps[1]['url'] + '/thanks', evidence=str(self.evidence)))
        self.assertEqual(self.s.status()['applications'][0]['state'], 'submission_attempted')

    def test_authoritative_history_is_opt_in_not_default(self):
        self.policy['employment_record_authoritative'] = False; self.save_policy()
        self.assertIsNone(ProfileAnswers(self.root).resolve(self.question(), 'one', 'Example'))

    def test_company_affiliates_and_similar_names(self):
        resolver = ProfileAnswers(self.root)
        self.assertEqual(resolver.resolve(self.question(), 'one', 'Applied Materials')['value'], 'No')
        self.assertIsNone(resolver.resolve(self.question(), 'one', 'Acme Labs'))
        q = self.question(label='Have you ever worked for Example or its affiliates?')
        self.assertIsNone(resolver.resolve(q, 'one', 'Example'))
        self.assertIsNone(resolver.resolve(q, 'one', 'Example', ['Acme Labs']))
        self.assertEqual(resolver.resolve(q, 'one', 'Example', ['Other Business'])['value'], 'No')

    def test_changed_master_and_unbacked_registry_fail(self):
        self.master.write_text('{}')
        with self.assertRaisesRegex(ExecutionError, 'master_profile_changed'): ProfileAnswers(self.root)

    def test_family_termination_consent_and_credentials_are_not_inferred(self):
        resolver = ProfileAnswers(self.root)
        for text in ['Have your family ever been employed here?', 'Have you ever been terminated?',
                     'Accept Terms of Service', 'Password']:
            self.assertIsNone(resolver.resolve(self.question(label=text), 'one', 'Example'))

    def test_address_and_saved_application_override(self):
        q = self.question(label='Postal Code', key='contact.postal_code', kind='text', options=[])
        resolver = ProfileAnswers(self.root)
        self.assertEqual(resolver.resolve(q, 'one', 'Example')['value'], '12345')
        (self.base / 'answers/override.json').write_text(json.dumps(dict(scope='application:one',
            key='contact.postal_code', question='Postal Code', kind='text', value='54321', source='User fixture')))
        self.assertEqual(resolver.resolve(q, 'one', 'Example')['value'], '54321')

    def review(self, slug='one'):
        self.s.change(slug, 'select', {})
        self.s.change(slug, 'review', self.review_payload(slug))

    def test_only_one_active_application_and_no_unreviewed_submit(self):
        self.s.change('one', 'select', {})
        with self.assertRaisesRegex(ValueError, 'finish_active'): self.s.change('two', 'select', {})
        with self.assertRaisesRegex(ValueError, 'unreviewed'): self.s.change('one', 'attempt', {})

    def test_submission_click_budget_is_one_and_uncertainty_is_preserved(self):
        self.review(); attempt = self.s.change('one', 'attempt', {})
        self.assertEqual(attempt['click_budget'], 1)
        with self.assertRaisesRegex(ValueError, 'duplicate'): self.s.change('one', 'attempt', {})
        self.s.change('one', 'block', dict(kind='captcha', reason='CAPTCHA', evidence=str(self.evidence)))
        self.assertEqual(self.s.status()['applications'][0]['state'], 'submission_outcome_uncertain')
        with self.assertRaisesRegex(ValueError, 'already_processed'): self.s.change('one', 'select', {})

    def test_changed_attachment_prevents_submission(self):
        self.review(); self.resume.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'document_changed'): self.s.change('one', 'attempt', {})

    def test_recovery_budget_is_enforced_before_submission(self):
        self.s.change('one', 'select', {})
        payload = dict(reason='Expired session', evidence=str(self.evidence))
        self.s.change('one', 'recover', payload)
        with self.assertRaisesRegex(ValueError, 'recovery_budget'): self.s.change('one', 'recover', payload)

    def test_resolved_blocker_can_resume_without_resetting_history(self):
        self.s.change('one', 'select', {})
        self.s.change('one', 'block', dict(kind='unknown_question', reason='Missing new contract answer', evidence=str(self.evidence)))
        self.s.change('one', 'resume', {})
        self.assertEqual(self.s.status()['active'], 'one')
        self.assertEqual([x['event'] for x in self.s.status()['history']], ['select', 'block', 'resume'])

    def test_autofill_cannot_silently_replace_the_reviewed_resume(self):
        self.s.change('one', 'select', {})
        payload = dict(self.review_payload(), observed_filenames=['autofill-default.pdf', self.cover.name])
        with self.assertRaisesRegex(ValueError, 'resume_filename_mismatch'): self.s.change('one', 'review', payload)
        payload.update(observed_filenames=[self.resume.name, self.cover.name], source_verified=False)
        with self.assertRaisesRegex(ValueError, 'verified_values_upload_source'): self.s.change('one', 'review', payload)

    def test_confirmation_requires_matching_attempt_and_expected_host(self):
        self.review(); attempt = self.s.change('one', 'attempt', {})
        payload = dict(attempt_id='wrong', confirmation='Submitted', url=self.apps[0]['url'], evidence=str(self.evidence))
        with self.assertRaisesRegex(ValueError, 'matching_attempt'): self.s.change('one', 'confirm', payload)
        payload.update(attempt_id=attempt['attempt_id'], url='https://other.example.test/thanks')
        with self.assertRaisesRegex(ValueError, 'destination_mismatch'): self.s.change('one', 'confirm', payload)
        payload['url'] = self.apps[0]['url'] + '/thanks'
        self.s.change('one', 'confirm', payload)
        self.assertEqual(self.s.status()['counts'], {'submission_confirmed': 1, 'pending': 1})

    def rejected_attempt(self):
        self.review()
        attempt = self.s.change('one', 'attempt', {})
        receipt = self.s.change('one', 'consume', {'attempt_id': attempt['attempt_id']})
        observed = dict(outcome='validation_rejected', attempt_id=attempt['attempt_id'],
                        confirmation_present=False, form_present=True, errors=['Missing entry for required field: Email'],
                        url=self.apps[0]['url'], observed_at=receipt['at'])
        path = self.root / 'rejection.json'
        path.write_text(json.dumps(observed))
        return attempt, observed, path

    def test_explicit_validation_recovery_requires_new_review_and_is_bounded(self):
        attempt, observed, path = self.rejected_attempt()
        self.s.change('one', 'reject', dict(attempt_id=attempt['attempt_id'], evidence=str(path)))
        self.assertEqual(self.s.status()['applications'][0]['state'], 'filling')
        with self.assertRaisesRegex(ValueError, 'unreviewed'):
            self.s.change('one', 'attempt', {})
        self.s.change('one', 'review', self.review_payload())
        next_attempt = self.s.change('one', 'attempt', {})
        self.assertNotEqual(attempt['attempt_id'], next_attempt['attempt_id'])
        self.s.change('one', 'consume', dict(attempt_id=next_attempt['attempt_id']))
        with self.assertRaisesRegex(ValueError, 'recovery_budget'):
            self.s.change('one', 'reject', dict(attempt_id=next_attempt['attempt_id'], evidence=str(path)))

    def test_validation_recovery_cannot_clear_attempt_while_paused(self):
        attempt, observed, path = self.rejected_attempt()
        self.s.pause('Fixture pause')
        with self.assertRaisesRegex(ValueError, 'applications_paused'):
            self.s.change('one', 'reject', dict(attempt_id=attempt['attempt_id'], evidence=str(path)))
        self.assertEqual(self.s.status()['applications'][0]['attempt_id'], attempt['attempt_id'])

    def test_validation_recovery_rejects_ambiguous_or_stale_evidence(self):
        attempt, observed, path = self.rejected_attempt()
        for changes in [dict(outcome='unknown'), dict(confirmation_present=True), dict(form_present=False),
                        dict(attempt_id='other'), dict(errors=[]), dict(url='https://other.test/jobs/one'),
                        dict(url=self.apps[0]['url'] + '/other'), dict(observed_at='2020-01-01T00:00:00Z'),
                        dict(observed_at='2099-01-01T00:00:00Z'), dict(observed_at='invalid'),
                        dict(observed_at='2026-10-23T00:00:00')]:
            with self.subTest(changes=changes):
                path.write_text(json.dumps(dict(observed, **changes)))
                with self.assertRaisesRegex(ValueError, 'explicit_portal_validation'):
                    self.s.change('one', 'reject', dict(attempt_id=attempt['attempt_id'], evidence=str(path)))
                self.assertEqual(self.s.status()['applications'][0]['attempt_id'], attempt['attempt_id'])

    def test_tracker_sync_counts_only_confirmed_receipts_and_is_replayable(self):
        for name, rows in [('.yapply/tracker.json', []), ('applications/tracker.json', {})]:
            path = self.root / name; path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({'applications': rows}))
        self.review(); attempt = self.s.change('one', 'attempt', {})
        self.s.change('one', 'confirm', dict(attempt_id=attempt['attempt_id'], confirmation='Submitted',
            url=self.apps[0]['url'] + '/thanks', evidence=str(self.evidence)))
        self.assertEqual(self.s.sync(), {'confirmed_synced': 1})
        self.s.sync()
        self.assertEqual(len(json.loads((self.root / '.yapply/tracker.json').read_text())['applications']), 1)
        self.evidence.write_text('changed')
        with self.assertRaisesRegex(ValueError, 'evidence_changed'): self.s.sync()


if __name__ == '__main__': unittest.main()

class DestinationTransitionTests(unittest.TestCase):
    def test_microsoft_preserves_posting(self):
        from application_supervisor import same_destination
        base='https://apply.careers.microsoft.com/careers/job/123'
        self.assertTrue(same_destination(base,'https://apply.careers.microsoft.com/careers/apply?pid=123'))
        self.assertFalse(same_destination(base,'https://apply.careers.microsoft.com/careers/apply?pid=456'))
        self.assertFalse(same_destination(base,'https://elsewhere.example/careers/apply?pid=123'))
    def test_workday_retains_full_job_path(self):
        from application_supervisor import same_destination
        base='https://example.myworkdayjobs.com/en-US/Jobs/job/City/Intern_R123'
        self.assertTrue(same_destination(base,base+'/apply'))
        self.assertFalse(same_destination(base,base.replace('R123','R456')+'/apply'))
        no_locale=base.replace('/en-US','')
        self.assertTrue(same_destination(no_locale,base+'/apply/applyManually'))
        self.assertTrue(same_destination(no_locale,base+'/apply/useMyLastApplication'))
        self.assertFalse(same_destination(no_locale,base.replace('/Jobs/','/OtherTenant/')+'/apply/applyManually'))
        self.assertFalse(same_destination(no_locale,base.replace('R123','R456')+'/apply/applyManually'))
        self.assertFalse(same_destination(no_locale,base+'/apply/arbitrary'))
