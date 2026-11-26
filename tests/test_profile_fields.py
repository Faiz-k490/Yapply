"""Replay captured Scale AI field labels locally with fictional profile facts."""
import copy
import json
from pathlib import Path
import unittest

import test_application_supervisor as fixtures
from application_supervisor import sha
from yapply_execution.profile_answers import ProfileAnswers


class ProfileFieldTests(unittest.TestCase):
    save_policy = fixtures.PilotTests.save_policy

    def setUp(self):
        fixtures.PilotTests.setUp(self)
        self.master_data = {'sections': [{'type': 'education', 'entries': [{
            'title': 'Example University — Example City, AL',
            'subtitle': 'B.S. in Computer Science · Honors College · GPA 3.68',
            'date': 'Expected May 2028'}]}],
            '_application_facts': {'degree_start_month': 'August', 'degree_start_year': 2025}}
        self.profile_path = self.root/'.yapply/profile.json'
        self.profile_data = json.loads(self.profile_path.read_text())
        self.profile_data['identity'].update(phone='(205) 555-0123')
        self.profile_data['identity']['address'].update(city='Example City', country='US')
        self.profile_data['facts'] = [{'id': 'education-current', 'category': 'education',
                                     'statement': 'Computer Science sophomore at Example University.'}]
        self.profile_path.write_text(json.dumps(self.profile_data))
        self.update_master()
        self.availability = self.base/'answers/availability.json'
        self.availability.write_text(json.dumps(dict(
            key='availability.summer_2027_window', scope='global', kind='text',
            question='Which twelve-week window can you commit to?', constraints={'period':'summer_2027'},
            value='May–August 2027; available full-time for 12 weeks. Exact start and end dates not specified.',
            source='User confirmed in fixture')))
        self.page = json.loads((Path(__file__).parent/'fixtures/executor/scale-ai-fields.json').read_text())

    def update_master(self):
        self.master.write_text(json.dumps(self.master_data))
        self.policy['master_profile_sha256'] = sha(self.master)
        self.save_policy()

    def resolve(self, page=None, context=None):
        return ProfileAnswers(self.root).resolve_page(page or self.page, 'scale-role', 'Scale AI',
            context or {'jurisdiction': 'US', 'timeframe': 'summer_2027'})

    def test_captured_form_resolves_all_thirteen_required_fields(self):
        result = self.resolve()
        self.assertEqual(result['unresolved'], [])
        self.assertEqual(result['disposition'], 'fill')
        answers = {a['selector']:a for a in result['answers']}
        required = [f for f in self.page['fields'] if f['required']]
        self.assertEqual(len(required), 13)
        self.assertTrue(all(f['selector'] in answers for f in required))
        for selector, value in {'#candidate-location':'Example City', '#school--0':'Example University',
                '#degree--0':'Bachelor of Science', '#discipline--0':'Computer Science',
                '#start-year--0':'2025', '#end-year--0':'2028',
                '#question_9090578005':'Yes', '#question_9090579005':'Yes'}.items():
            self.assertEqual(answers[selector]['value'], value)
            self.assertTrue(answers[selector]['source']['file'])
        self.assertTrue(answers['#degree--0']['option_pending'])
        self.assertIn('Gender', result['skipped_optional'])
        self.assertIn('Preferred First Name', result['skipped_optional'])

    def test_epic_numeric_months_keep_education_scope(self):
        page={'url':'https://www.epicgames.com/site/careers/jobs/123','fields':[
            dict(selector='input[name="educations[0].start_date.month"]',label='Start Date Month',type='number',required=True,value=''),
            dict(selector='input[name="educations[0].end_date.month"]',label='End Date Month',type='number',required=True,value='')]}
        result=self.resolve(page)
        self.assertEqual([a['value'] for a in result['answers']],['8','5'])
        page['fields'][0]['selector']='input[name="educations[1].start_date.month"]'
        self.assertTrue(self.resolve(page)['unresolved'])

    def test_dropdown_equivalents_use_only_observed_options(self):
        p=copy.deepcopy(self.page)
        replacements={'#degree--0':["Bachelor's Degree", "Master's Degree"],
                      '#school--0':['The Example University','Another University']}
        for f in p['fields']:
            if f['selector'] in replacements:
                f['options']=[{'label':o,'value':str(i)} for i,o in enumerate(replacements[f['selector']])]
        answers={a['selector']:a for a in self.resolve(p)['answers']}
        self.assertEqual(answers['#degree--0']['value'], "Bachelor's Degree")
        self.assertEqual(answers['#school--0']['value'], 'The Example University')
        self.assertFalse(answers['#degree--0']['option_pending'])
        next(f for f in p['fields'] if f['selector']=='#degree--0')['options']=[{'label':"Master's Degree",'value':'m'}]
        self.assertIn('exact_education_option_required',[x['reason'] for x in self.resolve(p)['unresolved']])

    def test_missing_enrollment_or_multiple_degrees_is_not_guessed(self):
        self.profile_data['facts']=[];self.profile_path.write_text(json.dumps(self.profile_data))
        self.assertIn("I'm a current student aiming to complete my degree in either Fall 2027 or Spring 2028.*",
                      [x['label'] for x in self.resolve()['unresolved']])
        self.master_data['sections'][0]['entries'].append(copy.deepcopy(self.master_data['sections'][0]['entries'][0]))
        self.update_master()
        self.assertIn('School*',[x['label'] for x in self.resolve()['unresolved']])

    def test_employment_dates_and_second_education_record_are_not_reused(self):
        p=copy.deepcopy(self.page)
        for f in p['fields']:
            if f['selector']=='#start-year--0': f['selector']='#employment-start'
            if f['selector']=='#school--0': f['selector']='#school--1'
        unknown=[x['label'] for x in self.resolve(p)['unresolved']]
        self.assertIn('Start date year',unknown);self.assertIn('School*',unknown)

    def test_availability_keeps_scope_period_and_exact_window(self):
        label='I confirm my availability for a Summer 2027 (May/June start) Internship*'
        self.assertIn(label,[x['label'] for x in self.resolve(context={'period':'summer_2028'})['unresolved']])
        raw=json.loads(self.availability.read_text());raw['scope']='employer:Other'
        self.availability.write_text(json.dumps(raw))
        self.assertIn(label,[x['label'] for x in self.resolve()['unresolved']])
        raw['scope']='global';raw['value']='Exact availability is unknown.'
        self.availability.write_text(json.dumps(raw))
        self.assertIn(label,[x['label'] for x in self.resolve()['unresolved']])

    def test_saved_date_override_and_conflicts_are_preserved(self):
        raw=dict(scope='global',key='education.current_degree.expected_graduation_date',
                 question='Expected graduation date',kind='text',value='2029-05',source='User confirmed in fixture')
        (self.base/'answers/grad.json').write_text(json.dumps(raw))
        answers={a['selector']:a for a in self.resolve()['answers']}
        self.assertEqual(answers['#end-year--0']['value'],'2029')
        self.assertEqual(answers['#question_9090579005']['value'],'No')
        (self.base/'answers/conflict.json').write_text(json.dumps(dict(raw,value='2028-05')))
        self.assertIn('conflicting_verified_answers',[x['reason'] for x in self.resolve()['unresolved']])

    def test_gpa_is_projected_from_master_and_snapshot_matches_direct_lookup(self):
        p=copy.deepcopy(self.page)
        p['fields'].append(dict(selector='#gpa',label='Undergraduate GPA*',type='text',value='',required=True))
        result=self.resolve(p)
        self.assertEqual(next(a['value'] for a in result['answers'] if a['selector']=='#gpa'),'3.68')
        snapshot=ProfileAnswers(self.root).compile()['path']
        replay=ProfileAnswers(self.root,snapshot).resolve_page(p,'scale-role','Scale AI',{'jurisdiction':'US','timeframe':'summer_2027'})
        self.assertEqual(result,replay)
