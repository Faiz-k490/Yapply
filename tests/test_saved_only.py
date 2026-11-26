"""Saved facts -> fill, missing facts -> park. No employer or browser access."""
import json
import unittest

import test_application_supervisor as fixtures
from application_supervisor import Supervisor, sha
from yapply_execution.profile_answers import ProfileAnswers
from yapply_execution.packet import reuse, verify


class SavedOnlyTests(unittest.TestCase):
    save_policy = fixtures.PilotTests.save_policy
    review_payload = fixtures.PilotTests.review_payload

    def setUp(self):
        fixtures.PilotTests.setUp(self)
        self.policy['execution_strategy'] = 'saved-only'
        self.save_policy()
        self.s = Supervisor(self.root, 'test-pilot', 'fixture-owner')

    def page(self, required=False):
        return dict(url=self.apps[0]['url'], fields=[
            dict(selector='#name', label='Full Name', type='text', required=True, value=''),
            dict(selector='#missing', label='Unrecorded project detail', type='text', required=required, value='')])

    def catalog(self):
        path = self.root / 'output/role-library/catalog.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(families={'swe': {'variants': {'default': {
            'resume': str(self.resume), 'cover_letter': str(self.cover)}}}},
            output_hashes={str(self.resume): sha(self.resume), str(self.cover): sha(self.cover)})))
        return path

    def test_saved_answer_used_optional_missing_left_empty(self):
        result = ProfileAnswers(self.root).resolve_page(self.page(), 'one', 'Example')
        self.assertEqual(result['disposition'], 'fill')
        self.assertEqual(result['answers'][0]['value'], 'Example Candidate')
        self.assertEqual(result['skipped_optional'], ['Unrecorded project detail'])

    def test_required_unknown_parks_atomically_and_next_row_can_start(self):
        self.s.change('one', 'select', {})
        result = self.s.route_page(dict(page=self.page(True), slug='one', evidence=str(self.evidence)))
        self.assertTrue(result['parked'])
        self.assertEqual(result['answers'], [])
        self.assertIsNone(self.s.status()['active'])
        self.assertEqual(self.s.status()['applications'][0]['state'], 'blocked')
        self.assertEqual(self.s.change('two', 'select', {})['state'], 'filling')

    def test_optional_untrusted_prefill_is_not_silently_submitted(self):
        p = self.page(); p['fields'][1]['value'] = 'Unverified extension guess'
        self.assertEqual(ProfileAnswers(self.root).resolve_page(p, 'one', 'Example')['disposition'], 'skip')

    def test_no_recovery_and_no_automatic_revisit(self):
        self.s.change('one', 'select', {})
        with self.assertRaisesRegex(ValueError, 'saved_only_no_retry'):
            self.s.change('one', 'recover', dict(reason='Try again', evidence=str(self.evidence)))
        self.s.change('one', 'block', dict(kind='portal_broken', reason='Unsupported control', evidence=str(self.evidence)))
        with self.assertRaisesRegex(ValueError, 'blocker_resolution_required'):
            self.s.change('one', 'resume', {})

    def test_hard_call_limit_parks_and_releases_owner(self):
        self.s.change('one', 'select', {})
        self.s.change('one', 'gate', {'tool_calls': 20})
        result = self.s.change('one', 'gate', {})
        self.assertFalse(result['allowed'])
        self.assertEqual(result['disposition'], 'skip')
        self.assertIsNone(self.s.status()['active'])
        self.s.change('two', 'select', {})

    def test_pause_blocks_routes_and_clicks(self):
        self.s.change('one', 'select', {})
        self.s.pause('Explicit stop')
        for event in ('gate', 'attempt', 'consume'):
            with self.assertRaisesRegex(ValueError, 'applications_paused'):
                self.s.change('one', event, {})
        with self.assertRaisesRegex(ValueError, 'applications_paused'):
            self.s.route_page(dict(page=self.page(), slug='one', evidence=str(self.evidence)))
        self.assertTrue(self.s.status()['paused'])

    def test_preparing_saved_references_does_not_resume(self):
        self.catalog(); self.s.pause('User stopped applications')
        reuse(self.root, dict(self.apps[0], family='swe'), self.root/'saved.json')
        ProfileAnswers(self.root).compile()
        self.assertTrue(self.s.status()['paused'])
        with self.assertRaisesRegex(ValueError, 'applications_paused'):
            self.s.change('one', 'select', {})

    def test_elapsed_limit_parks_without_a_retry(self):
        self.s.change('one', 'select', {})
        with self.s.transaction() as (_, data):
            data['applications'][0]['browser_seconds'] = 180
        result = self.s.change('one', 'gate', {})
        self.assertEqual(result['disposition'], 'skip')
        self.assertIsNone(self.s.status()['active'])
        with self.assertRaisesRegex(ValueError, 'budget_exhausted'):
            self.s.change('one', 'resume', {'resolution': 'new owner cannot reset budget'})

    def test_tracker_updates_do_not_invalidate_saved_facts(self):
        tracker = self.root / 'applications/tracker.json'; tracker.parent.mkdir()
        tracker.write_text(json.dumps({'applications': {}}))
        snapshot = ProfileAnswers(self.root).compile()['path']
        tracker.write_text(json.dumps({'applications': {'prior': {'company':'Example', 'status':'applied'}}}))
        ProfileAnswers.validate_snapshot(snapshot)
        self.assertEqual(ProfileAnswers(self.root, snapshot).resolve_page(self.page(), 'one', 'Example')['disposition'], 'fill')
        self.master.write_text('{"changed": true}')
        with self.assertRaisesRegex(ValueError, 'snapshot_stale'):
            ProfileAnswers.validate_snapshot(snapshot)

    def test_saved_documents_reused_without_new_claim_review(self):
        self.catalog()
        before = (self.resume.read_bytes(), self.cover.read_bytes())
        item = dict(self.apps[0], family='swe')
        prepared = reuse(self.root, item, self.root / 'saved-packet.json')
        docs = {k:v['path'] for k,v in prepared['documents'].items()}
        verify(self.root, item, prepared['packet']['path'], docs)
        # Additional private profile facts do not invalidate unchanged PDFs.
        self.master.write_text('{"extra_private_fact": true}')
        verify(self.root, item, prepared['packet']['path'], docs)
        self.assertEqual(before, (self.resume.read_bytes(), self.cover.read_bytes()))
        with self.assertRaisesRegex(ValueError, 'selection_mismatch'):
            verify(self.root, dict(item, family='other'), prepared['packet']['path'], docs)
        self.resume.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'document_mismatch'):
            verify(self.root, item, prepared['packet']['path'], docs)

    def test_missing_library_variant_is_skipped_without_fallback(self):
        self.catalog()
        with self.assertRaisesRegex(ValueError, 'variant_missing_skip'):
            reuse(self.root, dict(self.apps[0], family='swe', contact_variant='missing'), self.root/'saved.json')

    def test_saved_packet_can_finish_with_one_confirmed_attempt(self):
        self.catalog()
        item = dict(self.apps[0], family='swe')
        prepared = reuse(self.root, item, self.root/'saved-packet.json')
        with self.s.transaction() as (_, data):
            data['applications'][0]['family'] = 'swe'
        self.s.change('one', 'select', {})
        review = self.review_payload(); review['packet'] = prepared['packet']['path']
        self.s.change('one', 'review', review)
        attempt = self.s.change('one', 'attempt', {})
        self.s.change('one', 'consume', {'attempt_id': attempt['attempt_id']})
        with self.assertRaisesRegex(ValueError, 'already_consumed'):
            self.s.change('one', 'consume', {'attempt_id': attempt['attempt_id']})
        self.s.change('one', 'confirm', dict(attempt_id=attempt['attempt_id'],
            confirmation='Fictional application received', url=item['url'], evidence=str(self.evidence)))
        self.assertEqual(self.s.status()['applications'][0]['state'], 'submission_confirmed')
