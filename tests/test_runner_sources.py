"""Source correctness repairs needed before any local runner integration."""
import json
from pathlib import Path
import unittest

import test_application_supervisor as fixtures
from yapply_execution.common import file_hash
from yapply_execution.packet import reuse
from yapply_execution.profile_answers import ProfileAnswers


class RunnerSourceTests(unittest.TestCase):
    save_policy = fixtures.PilotTests.save_policy

    def setUp(self):
        fixtures.PilotTests.setUp(self)
        self.catalog = self.root / 'output/role-library/catalog.json'
        self.catalog.parent.mkdir(parents=True)
        variants = {}
        hashes = {}
        for variant, email in [('default', 'candidate@example.test'), ('amazon-aws', 'amazon@example.test')]:
            documents = {}
            for kind in ('resume', 'cover_letter'):
                path = self.root / f'{variant}-{kind}.pdf'
                path.write_text('Fictional reviewed document: ' + email)
                documents[kind] = str(path)
                hashes[str(path)] = file_hash(path)
            variants[variant] = dict(documents, email=email)
        self.library = {'families': {'swe': {'variants': variants}}, 'output_hashes': hashes}
        self.write_catalog()

    def write_catalog(self):
        self.catalog.write_text(json.dumps(self.library))

    def page(self):
        return {'url': self.apps[0]['url'], 'fields': [
            {'selector': '#email', 'label': 'Email', 'type': 'text', 'required': True, 'value': ''},
            {'selector': '#confirm', 'label': 'Confirm email', 'type': 'text', 'required': True, 'value': ''}]}

    def item(self, variant):
        return dict(self.apps[0], family='swe', contact_variant=variant)

    def test_both_variants_match_form_and_both_selected_documents(self):
        for variant in ('default', 'amazon-aws'):
            with self.subTest(variant=variant):
                item = self.item(variant)
                packet = reuse(self.root, item, self.root / (variant + '-packet.json'))
                result = ProfileAnswers(self.root, application=item).resolve_page(self.page(), 'one', 'Example')
                self.assertEqual(result['disposition'], 'fill')
                self.assertEqual([a['value'] for a in result['answers']], [packet['email']] * 2)
                for record in packet['documents'].values():
                    self.assertIn(packet['email'], Path(record['path']).read_text())
                for answer in result['answers']:
                    self.assertEqual(answer['source']['contact_variant'], variant)
                    self.assertEqual(answer['source']['sha256'], file_hash(self.catalog))

    def test_selected_contact_beats_a_generic_saved_email(self):
        resolver = ProfileAnswers(self.root)
        resolver.save_answer(dict(key='identity.email', question='Email', kind='text', value='other@example.test',
                                 scope='global', constraints={'exact_question': 'Email'}, source='Fictional test',
                                 provenance_kind='user_confirmed', confirmed_at='2026-10-27'))
        result = ProfileAnswers(self.root, application=self.item('amazon-aws')).resolve_page(self.page(), 'one', 'Example')
        self.assertEqual([a['value'] for a in result['answers']], ['amazon@example.test'] * 2)

    def test_snapshot_keeps_application_specific_selection(self):
        snapshot = ProfileAnswers(self.root).compile()['path']
        result = ProfileAnswers(self.root, snapshot, self.item('amazon-aws')).resolve_page(self.page(), 'one', 'Example')
        self.assertEqual(result['answers'][0]['value'], 'amazon@example.test')

    def test_missing_named_variant_parks_without_default_email(self):
        result = ProfileAnswers(self.root, application=self.item('absent')).resolve_page(self.page(), 'one', 'Example')
        self.assertEqual(result['disposition'], 'skip')
        self.assertEqual(result['answers'], [])

    def test_contact_mapping_cannot_override_a_different_question_meaning(self):
        resolver = ProfileAnswers(self.root, application=self.item('amazon-aws'))
        with self.assertRaisesRegex(ValueError, 'mapping_conflicts'):
            resolver.resolve(dict(label='Will you require sponsorship in the future?', key='identity.email',
                                  kind='text'), 'one', 'Example')

    def test_contact_selection_cannot_leak_between_applications(self):
        result = ProfileAnswers(self.root, application=self.item('amazon-aws')).resolve_page(self.page(), 'two', 'Example')
        self.assertEqual(result['disposition'], 'skip')
        self.assertEqual(result['answers'], [])

    def test_changed_document_and_missing_email_are_not_contact_authority(self):
        selected = self.library['families']['swe']['variants']['amazon-aws']
        selected.pop('email'); self.write_catalog()
        result = ProfileAnswers(self.root, application=self.item('amazon-aws')).resolve_page(self.page(), 'one', 'Example')
        self.assertEqual(result['disposition'], 'skip')
        selected['email'] = 'amazon@example.test'; self.write_catalog()
        with open(selected['resume'], 'w') as stream:
            stream.write('Changed bytes')
        result = ProfileAnswers(self.root, application=self.item('amazon-aws')).resolve_page(self.page(), 'one', 'Example')
        self.assertEqual(result['disposition'], 'skip')
        self.assertIn('saved_document_changed', result['unresolved'][0]['reason'])

    def test_supervisor_uses_ledger_selection_not_caller_selection(self):
        with self.s.transaction() as (_, state):
            state['applications'][0].update(family='swe', contact_variant='amazon-aws')
        self.s.change('one', 'select', {})
        result = self.s.route_page(dict(slug='one', page=self.page(), evidence=str(self.evidence),
                                       application=self.item('default')))
        self.assertEqual(result['answers'][0]['value'], 'amazon@example.test')

    def test_pause_and_resume_preserve_snapshot_but_pause_still_blocks(self):
        snapshot = ProfileAnswers(self.root).compile()['path']
        self.s.pause('Fictional pause')
        ProfileAnswers.validate_snapshot(snapshot)
        with self.assertRaisesRegex(ValueError, 'applications_paused'):
            self.s.change('one', 'select', {})
        self.s.enable(dict(explicit_resume=True, source='Fictional explicit resume'))
        ProfileAnswers.validate_snapshot(snapshot)

    def test_other_policy_changes_still_invalidate_snapshot(self):
        for key, value in [('employment_record_authoritative', False),
                           ('execution_strategy', 'saved-only'), ('new_policy_field', 'new constraint')]:
            with self.subTest(key=key):
                snapshot = ProfileAnswers(self.root).compile()['path']
                policy_path = self.base / 'operating-policy.json'
                policy = json.loads(policy_path.read_text()); policy[key] = value
                policy_path.write_text(json.dumps(policy))
                with self.assertRaisesRegex(ValueError, 'snapshot_stale'):
                    ProfileAnswers.validate_snapshot(snapshot)
                self.save_policy()

    def test_legacy_snapshot_retains_strict_validation(self):
        snapshot = ProfileAnswers(self.root).compile()['path']
        data = json.loads(Path(snapshot).read_text()); data['schema_version'] = 2
        with open(snapshot, 'w') as stream:
            json.dump(data, stream)
        self.s.pause('Fictional pause')
        with self.assertRaisesRegex(ValueError, 'snapshot_stale'):
            ProfileAnswers.validate_snapshot(snapshot)

    def test_profile_changes_still_invalidate_snapshot(self):
        snapshot = ProfileAnswers(self.root).compile()['path']
        path = self.root / '.yapply/profile.json'
        data = json.loads(path.read_text()); data['identity']['email'] = 'changed@example.test'
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, 'snapshot_stale'):
            ProfileAnswers.validate_snapshot(snapshot)


if __name__ == '__main__':
    unittest.main()
