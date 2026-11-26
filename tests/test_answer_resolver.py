"""Answer reuse must preserve meaning, scope, exact options and provenance."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from yapply_execution.answer_resolver import (
    GRADUATION, DEGREE_START, RELOCATION, read_answers, resolve, validate_mapped_answer,
)
from yapply_execution.common import ExecutionError


class ResolverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp.name)
        self.bank = self.workspace / '.yapply/execution/answers'
        self.bank.mkdir(parents=True)
        self.question = dict(label='What is your expected graduation date?', kind='select', required=True,
                             options=['Before September 2027', 'December 2027 - August 2028',
                                      'December 2028 - August 2029', 'September 2029 or later'])

    def tearDown(self):
        self.temp.cleanup()

    def save(self, name, key=GRADUATION, value='2028-05', scope='global', kind='text', question='Expected graduation month and year'):
        raw = dict(scope=scope, key=key, question=question, kind=kind, value=value, source='User confirmed in fixture')
        path = self.bank / (name + '.json')
        path.write_text(json.dumps(raw))
        return path, raw

    def resolve(self, question=None):
        return resolve(question or self.question, read_answers(self.workspace, 'example', 'Example'), 'example')

    def test_new_wording_uses_verified_date_and_exact_displayed_range(self):
        _, raw = self.save('graduation')
        value, source = self.resolve()
        self.assertEqual(value, 'December 2027 - August 2028')
        self.assertEqual(source['mapping']['transform'], 'month_interval')
        validate_mapped_answer(raw, dict(self.question, value=value), source)

    def test_changed_options_and_invented_values_cannot_reuse_mapping(self):
        _, raw = self.save('graduation')
        value, source = self.resolve()
        for change in ({'value':'December 2028 - August 2029'}, {'options':['Anytime']}, {'label':'Do you need sponsorship?'}):
            question = dict(self.question, value=value);question.update(change)
            with self.assertRaises(ExecutionError):validate_mapped_answer(raw,question,source)

    def test_date_range_boundaries_and_ambiguous_ranges(self):
        self.save('graduation',value='2028-08')
        self.assertEqual(self.resolve()[0],'December 2027 - August 2028')
        self.save('graduation',value='2028-09')
        with self.assertRaisesRegex(ExecutionError,'date_option_missing'):self.resolve()
        self.save('graduation',value='2028-05')
        q=dict(self.question,options=['January 2028 - December 2028','May 2028'])
        with self.assertRaisesRegex(ExecutionError,'date_option_missing_or_ambiguous'):self.resolve(q)
        q=dict(self.question,options=['Spring 2028','Fall 2028'])
        with self.assertRaisesRegex(ExecutionError,'unsupported_date_option'):self.resolve(q)

    def test_start_date_and_free_text_graduation_are_distinct(self):
        self.save('graduation')
        self.save('start',key=DEGREE_START,value='2025-08')
        self.assertEqual(self.resolve(dict(label='When did you start your current degree?',kind='text',required=True,options=[]))[0],'August 2025')
        self.assertEqual(self.resolve(dict(self.question,kind='text',options=[]))[0],'May 2028')

    def test_application_preference_override_and_same_scope_conflict(self):
        self.save('general')
        self.save('specific',scope='application:example',value='2029-05')
        self.assertEqual(self.resolve()[0],'December 2028 - August 2029')
        self.save('specific_conflict',scope='application:example',value='2028-05')
        with self.assertRaisesRegex(ExecutionError,'conflicting_verified_answers'):self.resolve()

    def test_global_employer_conflict_and_other_employer_exclusion(self):
        self.save('general')
        self.save('other',scope='employer:Other',value='2030-05')
        self.assertEqual(self.resolve()[0],'December 2027 - August 2028')
        self.save('employer',scope='employer:Example',value='2030-05')
        with self.assertRaisesRegex(ExecutionError,'conflicting_verified_answers'):self.resolve()

    def test_relocation_does_not_choose_preference_or_unknown_cities(self):
        self.save('relocation',key=RELOCATION,value=True,kind='checkbox')
        q=dict(label='Select all locations you would be open to being placed for an in-person internship',kind='multiselect',required=True,options=['San Francisco','Sunnyvale'])
        self.assertEqual(self.resolve(q)[0],q['options'])
        self.assertIsNone(self.resolve(dict(q,label='Please select your top preferred location',kind='select')))
        with self.assertRaisesRegex(ExecutionError,'relocation_options_need_review'):
            self.resolve(dict(q,options=['San Francisco','Toronto']))

    def test_employment_consent_and_sponsorship_are_not_inferred(self):
        self.save('graduation');self.save('relocation',key=RELOCATION,value=True,kind='checkbox')
        for label in ('Are you legally authorized to work in the United States?', 'Do you need sponsorship now?',
                      'Do you need future sponsorship?', 'Have you worked at Example?', 'Applicant Privacy Acknowledgement'):
            self.assertIsNone(self.resolve(dict(self.question,label=label,options=['Yes','No'])))

    def test_exact_question_still_requires_matching_control_and_option(self):
        self.save('custom',key='custom',question='Which session?',kind='select',value='Summer Internship')
        q=dict(label='Which session?',kind='select',required=True,options=['Summer 2027 Internship'])
        with self.assertRaisesRegex(ExecutionError,'exact_option_required'):self.resolve(q)

    def test_verified_non_compete_answer_reuses_observed_required_wording(self):
        self.save('non-compete', key='employment.non_compete', kind='select', value='No',
                  question='Have you signed a non-compete agreement?')
        q=dict(label='Have you entered into a non-compete agreement with a current or prior employer?*',
               kind='select', required=True, options=['Yes','No'])
        self.assertEqual(self.resolve(q)[0], 'No')


if __name__ == '__main__':
    unittest.main()
