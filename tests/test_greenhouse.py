"""Public intake contracts and a local page fixture; no employer traffic."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from yapply_execution.adapters.greenhouse_intake import exact_option, inspect, resolve_destination
from yapply_execution.adapters.greenhouse_packet import validate_receipt
from yapply_execution.adapters.greenhouse import GreenhouseAdapter
from yapply_execution.state import State, ExecutionError, digest, file_hash


class IntakeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.workspace=Path(self.temp.name).resolve()
        self.slug='example-intern';self.url='https://job-boards.greenhouse.io/example/jobs/123'
        base=self.workspace/'.yapply/applications'/self.slug;base.mkdir(parents=True)
        (self.workspace/'.yapply/profile.json').write_text(json.dumps({'identity':{'name':'Jordan Lee','email':'jordan@example.test','phone':'5550100','links':{}},'facts':[]}))
        (base/'job.json').write_text(json.dumps({'company':'Example','role':'Engineering Intern','url':self.url}))
        (base/'output').mkdir();(base/'output/resume.pdf').write_bytes(b'%PDF-1.4 fixture')
        self.posting=dict(id=123,title='Engineering Intern',company_name='Example',questions=[
            dict(label='First Name',required=True,fields=[dict(name='first_name',type='input_text',values=[])]),
            dict(label='Resume/CV',required=True,fields=[dict(name='resume',type='input_file',values=[])])])
        self.root=self.workspace/'.yapply/execution/v2-live'
        self.packet=self.intake();self.state=State(self.root)

    def tearDown(self):self.temp.cleanup()
    def intake(self):return inspect(self.workspace,self.slug,getter=lambda _:json.dumps(self.posting))

    def test_exact_option_does_not_collapse_terms(self):
        with self.assertRaises(ExecutionError):exact_option('Summer Internship',['Summer 2027 Internship'])
        self.assertEqual(exact_option('Summer 2027 Internship',['Summer 2027 Internship']),'Summer 2027 Internship')

    def test_custom_company_url_requires_an_observed_board(self):
        self.assertEqual(resolve_destination('https://example.com/jobs?gh_jid=123',lambda _:'<iframe src="'+self.url+'"></iframe>'),('example','123'))
        with self.assertRaises(ExecutionError):resolve_destination('https://example.com/jobs?gh_jid=123',lambda _:'no board')
        with self.assertRaises(ExecutionError):resolve_destination('https://greenhouse.io.evil.test/example/jobs/123')

    def test_unknown_required_questions_are_consolidated_before_browser(self):
        for n in range(2):self.posting['questions'].append(dict(label='Unknown '+str(n),required=True,fields=[dict(name='q'+str(n),type='input_text',values=[])]))
        packet=self.intake();self.assertEqual(len(packet['missing']),2)
        with self.assertRaises(ExecutionError):self.state.put(self.slug,packet)

    def test_other_employer_answers_are_not_reused(self):
        path=self.workspace/'.yapply/execution/answers/other.json';path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(scope='employer:Other',key='history',question='Worked here before?',kind='select',value='No',source='User confirmed')))
        self.posting['questions'].append(dict(label='Worked here before?',required=True,fields=[dict(name='history',type='multi_value_single_select',values=[dict(label='Yes'),dict(label='No')])]))
        self.assertEqual(self.intake()['missing'][0]['key'],'history')

    def test_live_provenance_and_documents_are_pinned(self):
        self.state.put(self.slug,self.packet)
        Path(self.packet['documents']['resume']['path']).write_bytes(b'changed')
        with self.assertRaisesRegex(ExecutionError,'document_changed'):self.state.validate_packet(self.packet)

    def test_changed_source_facts_invalidate_packet(self):
        self.state.put(self.slug,self.packet)
        (self.workspace/'.yapply/profile.json').write_text('{}')
        with self.assertRaisesRegex(ExecutionError,'source_changed'):self.state.validate_packet(self.packet)

    def test_fake_actor_and_unprepared_live_packet_cannot_be_approved(self):
        fingerprint=self.state.put(self.slug,self.packet)
        with self.assertRaisesRegex(ExecutionError,'local_user'):self.state.approve(self.slug,fingerprint,'synthetic-test-user')
        with self.assertRaisesRegex(ExecutionError,'prepare_and_verify'):self.state.approve(self.slug,fingerprint,'local-user')

    def test_demographic_capture_clears_approval_and_cannot_change_identity_fields(self):
        self.state.put(self.slug,self.packet);gen=self.state.start(self.slug)
        self.state.verified(self.slug,gen,{})
        self.state.approve(self.slug,digest(self.packet),'local-user')
        answer=dict(label='Gender',kind='select',value='Decline to self identify',options=['Decline to self identify'],required=False,demographic=True,source=dict(type='simplify-autofill',ref='observed-in-browser'))
        self.state.capture_demographics(self.slug,gen,{'gender':answer})
        self.assertIsNone(self.state.status(self.slug)['approval'])
        with self.assertRaises(ExecutionError):self.state.capture_demographics(self.slug,gen,{'first_name':answer})

    def test_confirmation_requires_identity_and_local_evidence(self):
        with self.assertRaises(ExecutionError):validate_receipt(self.packet,dict(url=self.url+'/confirmation',heading='Thank you for applying',identity=self.packet['identity'],observed_at='2026-10-21'),self.root)

    def test_observed_live_receipt_projects_both_trackers_idempotently(self):
        for relative,data in [('applications/tracker.json',{'applications':{self.slug:{'status':'prepared'}}}),('.yapply/tracker.json',{'applications':[{'slug':self.slug,'status':'ready'}]})]:
            path=self.workspace/relative;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(data))
        self.state.put(self.slug,self.packet);gen=self.state.start(self.slug)
        self.state.verified(self.slug,gen,{})
        self.state.approve(self.slug,digest(self.packet),'local-user')
        attempt=self.state.intent(self.slug,gen,0)
        text=self.root/'observed.txt';text.write_text('Thank you for applying')
        screenshot=self.root/'observed.png';screenshot.write_bytes(b'fixture screenshot')
        receipt=dict(application=self.slug,identity=self.packet['identity'],packet_hash=digest(self.packet),confirmation_id='observed-test',url=self.url+'/confirmation',heading='Thank you for applying',observed_at='2026-10-21T12:00:00+00:00',text=dict(path=str(text),sha256=file_hash(text)),screenshot=dict(path=str(screenshot),sha256=file_hash(screenshot)))
        self.state.confirm(self.slug,receipt);self.state.project();self.state.project()
        for relative in ('applications/tracker.json','.yapply/tracker.json'):
            data=json.loads((self.workspace/relative).read_text())['applications'];row=data[self.slug] if isinstance(data,dict) else data[0]
            self.assertEqual(row['status'],'applied');self.assertEqual(row['submission_receipt'],attempt)
            self.assertEqual(row['applied_on'],'2026-10-21');self.assertTrue(Path(row['submission_evidence']).is_file())

    def test_source_label_alone_cannot_authorize_fabricated_value(self):
        changed=copy.deepcopy(self.packet);changed['answers']['first_name']['value']='Invented'
        with self.assertRaisesRegex(ExecutionError,'profile_value_mismatch'):self.state.validate_packet(changed)

    def test_mapped_date_survives_intake_validation_and_invalidates_when_source_changes(self):
        path=self.workspace/'.yapply/execution/answers/graduation.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(scope='global',key='education.current_degree.expected_graduation_date',
            question='Graduation month and year',kind='text',value='2028-05',source='User confirmed in fixture')))
        self.posting['questions'].append(dict(label='What is your expected graduation date?',required=True,
            fields=[dict(name='graduation',type='multi_value_single_select',values=[dict(label='December 2027 - August 2028')])]))
        packet=self.intake()
        self.assertEqual(packet['missing'],[])
        self.assertEqual(packet['answers']['graduation']['value'],'December 2027 - August 2028')
        self.state.put(self.slug,packet)
        changed=copy.deepcopy(packet);changed['answers']['graduation']['value']='Wrong'
        with self.assertRaisesRegex(ExecutionError,'mapping_value_mismatch'):self.state.validate_packet(changed)
        raw=json.loads(path.read_text());raw['value']='2029-05';path.write_text(json.dumps(raw))
        with self.assertRaisesRegex(ExecutionError,'source_changed'):self.state.validate_packet(packet)

    def test_unresolved_mapping_is_consolidated_with_other_missing_facts(self):
        path=self.workspace/'.yapply/execution/answers/graduation.json';path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(scope='global',key='education.current_degree.expected_graduation_date',
            question='Graduation month and year',kind='text',value='2028-05',source='User confirmed in fixture')))
        self.posting['questions'].extend([
            dict(label='What is your expected graduation date?',required=True,fields=[dict(name='graduation',type='multi_value_single_select',values=[dict(label='Spring 2028')])]),
            dict(label='Have you worked here before?',required=True,fields=[dict(name='history',type='input_text',values=[])])])
        missing=self.intake()['missing']
        self.assertEqual({x['key'] for x in missing},{'graduation','history'})
        self.assertEqual(next(x for x in missing if x['key']=='graduation')['reason'],'unsupported_date_option')

    def test_handoff_resumes_partial_fill_and_stops_after_submission_intent(self):
        import threading
        from yapply_execution.service import Service
        service=Service.__new__(Service)
        service.app=self.slug;service.live=True;service.state=self.state
        service.root=self.root;service.mutex=threading.RLock();service.browser=object()
        self.state.put(self.slug,self.packet)
        service.generation=self.state.start(self.slug)
        self.state.pause(self.slug,True)
        service.blocked='captcha_user_takeover_required'
        service.action=Mock(return_value={})
        service.capture_demographics=Mock()
        service.verify=Mock(return_value={'verified':True})
        self.assertEqual(service.resume(),{'verified':True})
        self.assertEqual([c.args[0] for c in service.action.call_args_list],['set','upload','snapshot'])
        service.capture_demographics.assert_called_once()
        self.state.verified(self.slug,service.generation,{})
        self.state.approve(self.slug,digest(self.packet),'local-user')
        self.state.intent(self.slug,service.generation,0)
        service.action.reset_mock()
        with self.assertRaisesRegex(ExecutionError,'reconcile_before_resume'):service.resume()
        service.action.assert_not_called()


PAGE='''<!doctype html><h1>Engineering Intern</h1><img alt="Example Logo">
<form onsubmit="event.preventDefault();fetch('/example/jobs/123/submit',{method:'POST'}).then(()=>location.href='/example/jobs/123/confirmation')">
<label for="first_name">First Name</label><input id="first_name" required>
<label for="school--0">School</label><div class="select-shell"><input id="school--0" role="combobox" onclick="document.querySelector('#options').hidden=false"><span data-selected-value></span><div id="options" hidden><div role="option" onclick="document.querySelector('[data-selected-value]').textContent=this.textContent;document.querySelector('#school--0').value='';this.parentNode.hidden=true">Example University</div></div></div>
<div role="group" aria-label="Resume/CV*" id="upload"><label for="resume">Resume/CV</label><input id="resume" type="file" onchange="uploadFixture(this)"></div>
<script>function uploadFixture(input){const name=input.files[0].name;input.remove();document.querySelector('#upload').insertAdjacentHTML('beforeend','<div role="progressbar">Uploading</div>');setTimeout(()=>{document.querySelector('#upload').innerHTML='<div class="file-upload__filename"><span id="filename"></span><button type="button" aria-label="Remove file">X</button></div>';document.querySelector('#filename').textContent=name;},150);}</script>
<label for="loc_sf">San Francisco</label><input id="loc_sf" name="locations[]" type="checkbox"><label for="loc_sv">Sunnyvale</label><input id="loc_sv" name="locations[]" type="checkbox">
<label for="gender">Gender</label><select id="gender"><option value="">Select</option><option selected>Decline to self identify</option></select>
<button>Submit application</button></form>'''


@unittest.skipUnless(os.environ.get('YAPPLY_V2_BROWSER_TESTS')=='1','opt-in local Greenhouse browser fixture')
class BrowserTests(unittest.TestCase):
    def test_country_readback_distinguishes_shared_dial_codes(self):
        from playwright.sync_api import sync_playwright
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
            browser=pw.chromium.launch(channel='chrome',headless=True)
            page=browser.new_page()
            page.set_content('<div class="select__control"><div class="select__single-value"><div class="iti__flag iti__us"></div><span>+1</span></div><input id="country" role="combobox"></div>')
            adapter=GreenhouseAdapter(page,dict(packet={'answers':{}},root=tmp))
            self.assertEqual(adapter.read(page.locator('#country'),'select'),'United States')
            page.locator('.iti__flag').evaluate("e=>e.className='iti__flag iti__ca'")
            self.assertNotEqual(adapter.read(page.locator('#country'),'select'),'United States')
            browser.close()

    def test_one_page_controls_confirmation_and_no_second_click(self):
        from playwright.sync_api import sync_playwright
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
            root=Path(tmp);doc=root/'resume.pdf';doc.write_bytes(b'%PDF fixture')
            packet=dict(slug='example-intern',environment='live',identity=dict(company='Example',role='Engineering Intern',board='example',job_id='123'),url='https://job-boards.greenhouse.io/example/jobs/123',
                answers={'first_name':dict(label='First Name',kind='text',value='Jordan',required=True),
                         'school--0':dict(label='School',kind='select',value='Example University',required=True),
                         'locations[]':dict(label='Locations',kind='multiselect',value=['San Francisco','Sunnyvale'],required=True,options=['San Francisco','Sunnyvale'])},
                documents={'resume':dict(path=str(doc),sha256=file_hash(doc),label='Resume/CV',field='resume')})
            browser=pw.chromium.launch(channel='chrome',headless=True);context=browser.new_context();page=context.new_page();count=[]
            def route(r):
                path=r.request.url.split('greenhouse.io',1)[1]
                if path.endswith('/submit'):count.append(1);r.fulfill(status=200,body='ok')
                elif path.endswith('/confirmation'):r.fulfill(content_type='text/html',body='<h1>Thank you for applying</h1><p>Your application has been received.</p>')
                else:r.fulfill(content_type='text/html',body=PAGE)
            context.route('**/*',route)
            a=GreenhouseAdapter(page,dict(packet=packet,root=str(root)))
            a.execute({'operation':'open'})
            for key,answer in packet['answers'].items():a.set_field(key,answer)
            a.upload('resume',packet['documents']['resume'])
            self.assertEqual(page.locator('#resume').count(),0)
            group=a.upload_group(packet['documents']['resume'])
            self.assertFalse(a.uploaded_file_visible(group,'different.pdf'))
            observed=a.inspect_review();self.assertEqual(observed['unknown_controls'],[])
            self.assertEqual(observed['answers']['locations[]'],['San Francisco','Sunnyvale'])
            self.assertEqual(observed['demographics']['gender']['value'],'Decline to self identify')
            receipt=a.submit('one')['receipt'];self.assertEqual(count,[1]);validate_receipt(packet,receipt,root)
            self.assertEqual(a.reconcile()['receipt']['confirmation_id'],receipt['confirmation_id'])
            with self.assertRaises(ExecutionError):a.submit('two')
            page.goto(packet['url']+'?error=true')
            with self.assertRaisesRegex(ExecutionError,'posting_closed'):a.check_identity()
            browser.close()
