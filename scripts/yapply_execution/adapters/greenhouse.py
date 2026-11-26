"""One-page Greenhouse browser adapter. Never submits through a private API."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit

from ..state import ExecutionError, atomic_json, digest, file_hash
from .greenhouse_packet import BOARD_HOSTS, validate_receipt


class GreenhouseAdapter:
    board_hosts=BOARD_HOSTS
    allowed_hosts=BOARD_HOSTS | {'boards-api.greenhouse.io','job-boards.cdn.greenhouse.io',
        'grnhse-prod-jben-us-east-1.s3.amazonaws.com','api-geocode-earth-proxy.greenhouse.io','email-address-validator.us.greenhouse.io',
        'boards.cdn.greenhouse.io','recruiting.cdn.greenhouse.io','www.google.com','www.recaptcha.net','www.gstatic.com',
        'fonts.googleapis.com','fonts.gstatic.com','api.simplify.jobs','simplify.jobs',
        'chromewebstore.google.com','clients2.google.com','update.googleapis.com'}

    def __init__(self,page,options):
        self.page,self.options=page,options
        self.packet=options['packet'];self.root=Path(options['root'])
        self.used_attempts=set();self.uploaded={};self.network=[];self.record_network=False
        self.load_diagnostics=[]
        page.on('pageerror',lambda error:self.note_load('page_error',message=str(error).splitlines()[0][:400]))
        page.on('requestfailed',lambda request:self.note_load('request_failed',host=urlsplit(request.url).hostname,path=urlsplit(request.url).path,failure=request.failure))

    def note_load(self,event,**details):
        if len(self.load_diagnostics)<100:
            self.load_diagnostics.append(dict(event=event,**details))
            atomic_json(self.root/'page-load-diagnostics.json',self.load_diagnostics)

    def route_request(self,route):
        u=urlsplit(route.request.url)
        # Metadata only: no headers, cookies, query parameters, bodies or tokens.
        if self.record_network:
            self.network.append(dict(method=route.request.method,host=u.hostname,path=u.path,
                                     resource_type=route.request.resource_type))
            atomic_json(self.root/'submission-network.json',self.network)
        if u.scheme!='https' or u.hostname not in self.allowed_hosts:
            self.note_load('blocked_request',host=u.hostname,path=u.path)
            return route.abort()
        # Observe the first live submission; do not rewrite/replay employer POSTs.
        return route.continue_()

    def startup(self):
        pass

    def check_identity(self):
        u=urlsplit(self.page.url);expected=urlsplit(self.packet['url'])
        if parse_qs(u.query).get('error')==['true']:raise ExecutionError('posting_closed')
        if u.hostname!=expected.hostname or u.path.rstrip('/')!=expected.path:
            raise ExecutionError('destination_identity_changed')
        role=self.packet['identity']['role']
        if self.page.get_by_role('heading',name=role,exact=True).count()!=1:
            raise ExecutionError('role_identity_changed')
        company=self.packet['identity']['company']
        text_match=self.page.get_by_text(re.compile(r'^\s*(?:at\s+)?'+re.escape(company)+r'\s*$')).count()
        logo_match=self.page.get_by_role('img',name=company+' Logo',exact=True).count()
        if not text_match and logo_match!=1:
            raise ExecutionError('company_identity_changed')

    def blockers(self):
        self.check_identity()
        if self.page.get_by_text(re.compile(r'already applied',re.I)).count():
            raise ExecutionError('already_applied_parked')
        frames=self.page.locator('iframe[src*="recaptcha"][title*="challenge"]')
        if any(frames.nth(i).is_visible() for i in range(frames.count())):
            raise ExecutionError('captcha_user_takeover_required')
        if self.page.get_by_label(re.compile(r'verification code|security code|one.time code',re.I)).count():
            raise ExecutionError('security_code_user_takeover_required')

    def field(self,key,answer):
        # API field names first; then the exact accessible label (optional star).
        if key=='location' and self.page.locator('input[id="candidate-location"]').count()==1:
            return self.page.locator('input[id="candidate-location"]')
        group=self.page.locator('input[type="checkbox"][name='+json.dumps(key)+']')
        if answer.get('kind')=='multiselect' and group.count():return group
        for attr,value in [('id',key),('name',key),('name','job_application['+key+']')]:
            found=self.page.locator('input['+attr+'='+json.dumps(value)+'],select['+attr+'='+json.dumps(value)+'],textarea['+attr+'='+json.dumps(value)+']')
            if found.count()==1:return found
        label=re.compile(r'^\s*'+re.escape(answer['label'].strip())+r'\s*\*?\s*$')
        found=self.page.get_by_label(label)
        if found.count()!=1:raise ExecutionError('missing_or_ambiguous_field:'+key)
        return found

    def semantic_value(self,field,value):
        identity=field.get_attribute('id')
        if identity=='phone':
            expected=self.packet['answers'].get('phone',{}).get('value')
            if expected and re.sub(r'\D','',value)==re.sub(r'\D','',expected):return expected
        if identity=='country' and re.fullmatch(r'United States\s*(?:\+1)?',value):return 'United States'
        if identity=='candidate-location':
            expected=self.packet['answers'].get('location',{}).get('value')
            if expected=='Tuscaloosa, AL' and re.fullmatch(r'Tuscaloosa,\s*(?:AL|Alabama)(?:,\s*(?:United States(?: of America)?|USA|US))?',value):return expected
        return value

    def read(self,field,kind):
        if kind=='multiselect' and field.first.get_attribute('type')=='checkbox':
            return field.evaluate_all('els=>els.filter(e=>e.checked).map(e=>[...(e.labels||[])].map(l=>l.textContent.trim()).join(" "))')
        tag=field.evaluate('e=>e.tagName.toLowerCase()')
        if kind=='checkbox':return field.is_checked()
        if tag=='select':
            return field.locator('option:checked').inner_text()
        if kind in ('select','multiselect') or field.get_attribute('role')=='combobox':
            # React-select renders the committed label separately from its input.
            container=field.locator('xpath=ancestor::*[contains(@class,"select__control") or contains(@class,"select-shell") or contains(@class,"select__container")][1]')
            if not container.count():container=field.locator('xpath=..').locator('xpath=..')
            labels=container.locator('[class*="singleValue"],[class*="single-value"],[class*="multiValueLabel"],[class*="multi-value__label"],[data-selected-value]')
            values=labels.all_text_contents()
            if field.get_attribute('id')=='country' and len(values)==1 and values[0].strip()=='+1':
                if labels.locator('.iti__flag.iti__us').count()==1:return 'United States'
            if kind=='multiselect':return values
            return self.semantic_value(field,values[0].strip()) if len(values)==1 else ''
        return self.semantic_value(field,field.input_value())

    def set_field(self,key,answer):
        self.blockers();field=self.field(key,answer);kind=answer['kind'];value=answer['value']
        if answer.get('demographic'):raise ExecutionError('demographics_owned_by_simplify')
        if value is None:value=[] if kind=='multiselect' else ''
        if kind=='multiselect' and field.first.get_attribute('type')=='checkbox':
            labels=field.evaluate_all('els=>els.map(e=>[...(e.labels||[])].map(l=>l.textContent.trim()).join(" "))')
            if len(labels)!=len(set(labels)) or set(labels)!=set(answer['options']):raise ExecutionError('checkbox_options_changed:'+key)
            for i,label in enumerate(labels):field.nth(i).set_checked(label in value)
        elif key in ('location','country') and field.get_attribute('role')=='combobox':
            if self.read(field,'select')!=value:
                toggle=field.locator('xpath=ancestor::*[contains(@class,"select__control")][1]').get_by_role('button',name='Toggle flyout',exact=True)
                if key=='country' and toggle.count():toggle.click()
                else:
                    field.click();field.fill(value)
                options=self.page.get_by_role('option')
                options.first.wait_for(state='visible')
                labels=options.all_text_contents()
                matches=[i for i,label in enumerate(labels) if self.semantic_value(field,label.strip())==value]
                if len(matches)!=1:
                    atomic_json(self.root/'unmatched-options.json',dict(key=key,options=labels))
                    raise ExecutionError('exact_location_or_country_option_missing:'+key)
                options.nth(matches[0]).click()
        elif kind=='text':
            if field.get_attribute('role')=='combobox':raise ExecutionError('unmapped_autocomplete:'+key)
            field.fill(value)
        elif kind=='checkbox':field.set_checked(value)
        elif kind in ('select','multiselect'):
            if field.evaluate('e=>e.tagName')=='SELECT':
                if value=='':field.select_option(value='')
                else:field.select_option(label=value)
            else:
                current=self.read(field,kind)
                if current!=value:
                    if value in ('',[]):
                        if current not in ('',[]):raise ExecutionError('unexpected_autofill_requires_clear:'+key)
                    else:
                        if kind=='multiselect' and current:raise ExecutionError('unexpected_multiselect_autofill:'+key)
                        for item in value if isinstance(value,list) else [value]:
                            field.click();field.fill(item)
                            option=self.page.get_by_role('option',name=item,exact=True)
                            option.first.wait_for(state='visible')
                            if option.count()!=1:raise ExecutionError('exact_option_not_found:'+key)
                            option.click()
        else:raise ExecutionError('unsupported_control:'+key)
        if self.read(field,kind)!=value:raise ExecutionError('field_readback_mismatch:'+key)
        return {'verified':True}

    def upload_group(self,document):
        # Observed Greenhouse component groups each attachment independently.
        return self.page.get_by_role('group',name=re.compile(r'^\s*'+re.escape(document['label']).replace('/',r'\/')+r'\s*\*?\s*$'))

    def uploaded_file_visible(self,group,filename):
        completed=group.locator('.file-upload__filename')
        return (completed.count()==1 and completed.is_visible()
                and completed.get_by_text(filename,exact=True).count()==1
                and completed.get_by_role('button',name='Remove file',exact=True).is_visible()
                and not group.get_by_role('progressbar').count()
                and not group.locator('.helper-text--error').count())

    def upload(self,key,document):
        self.blockers()
        path=Path(document['path']).resolve()
        if file_hash(path)!=document['sha256']:raise ExecutionError('document_changed')
        field=self.field(document.get('field',key),document)
        field.set_input_files(str(path))
        # The live component unmounts its input during upload; its completed
        # filename/removal UI appears only after the storage upload succeeds.
        group=self.upload_group(document)
        group.locator('.file-upload__filename').get_by_text(path.name,exact=True).wait_for(state='visible',timeout=10000)
        if not self.uploaded_file_visible(group,path.name):raise ExecutionError('upload_not_complete:'+key)
        self.uploaded[key]=dict(filename=path.name,sha256=document['sha256'],size=path.stat().st_size)
        return {'verified':True}

    def controls(self):
        return self.page.locator('input,select,textarea').evaluate_all('''els=>els.filter(e=>
            !['hidden','submit','button'].includes(e.type) && (e.type==='file'||e.getClientRects().length)).map(e=>({
            id:e.id,name:e.name,type:e.type,role:e.getAttribute('role'),required:e.required||e.getAttribute('aria-required')==='true',
            label:[...(e.labels||[])].map(l=>l.textContent.trim()).join(' ')||e.getAttribute('aria-label')||'',
            options:e.tagName==='SELECT'?[...e.options].filter(o=>o.value).map(o=>o.text):[]}))''')

    def inspect_review(self):
        self.blockers();answers={};demographics={};missing=[]
        known=set()
        for key,a in self.packet['answers'].items():
            field=self.field(key,a)
            known.update(field.evaluate_all('els=>els.map(e=>e.id||e.name)'))
            value=self.read(field,a['kind'])
            answers[key]=value
            if a.get('demographic'):
                demographics[key]=dict(a,value=value,source={'type':'simplify-autofill','ref':'observed-in-browser'})
                if a['required'] and value in ('',None,[]):missing.append(key)
        for key,doc in self.packet['documents'].items():
            known.add(doc.get('field',key))
            if key not in self.uploaded:raise ExecutionError('upload_not_verified:'+key)
            if not self.uploaded_file_visible(self.upload_group(doc),self.uploaded[key]['filename']):
                raise ExecutionError('attachment_changed_or_incomplete:'+key)
        unknown=[]
        for control in self.controls():
            key=control['id'] or control['name']
            if key in known:continue
            # CAPTCHA responses and extension widgets are not applicant answers.
            if not key or key.startswith(('g-recaptcha','simplify-')):continue
            label=control['label'].strip().rstrip('*').strip()
            demo=bool(re.search(r'\b(gender|race|ethnicity|veteran|disability)\b',label,re.I))
            if demo:
                kind='select' if control['type'].startswith('select') or control['role']=='combobox' else 'text'
                a=dict(label=label,kind=kind,required=control['required'],options=control['options'],demographic=True)
                value=self.read(self.field(key,a),kind)
                demographics[key]=dict(a,value=value,source={'type':'simplify-autofill','ref':'observed-in-browser'})
                if a['required'] and not value:missing.append(key)
            else:unknown.append(dict(control,label=label))
        invalid=self.page.locator('input,select,textarea').evaluate_all('''els=>els.filter(e=>
            e.getClientRects().length && (e.getAttribute('aria-invalid')==='true'||!e.checkValidity())).map(e=>e.id||e.name)''')
        observation=dict(answers=answers,documents=self.uploaded,demographics=demographics,missing_demographics=missing,unknown_controls=unknown,invalid_controls=invalid)
        atomic_json(self.root/'review-observation.json',observation)
        if unknown:atomic_json(self.root/(self.packet['slug']+'-observed-controls.json'),unknown)
        return observation

    def detect_confirmation(self):
        u=urlsplit(self.page.url);i=self.packet['identity']
        if u.hostname not in self.board_hosts or u.path.rstrip('/')!=f"/{i['board']}/jobs/{i['job_id']}/confirmation":return None
        heading=self.page.get_by_role('heading',name='Thank you for applying',exact=True)
        if heading.count()!=1:return None
        text=self.page.locator('body').inner_text();stamp=hashlib.sha256(text.encode()).hexdigest()
        text_path=self.root/('confirmation-'+stamp+'.txt');text_path.write_text(text);text_path.chmod(0o600)
        png=self.page.screenshot(full_page=True)
        screenshot=self.root/('confirmation-'+hashlib.sha256(png).hexdigest()+'.png');screenshot.write_bytes(png);screenshot.chmod(0o600)
        receipt=dict(application=self.packet['slug'],packet_hash=digest(self.packet),identity=i,
            confirmation_id='observed-'+stamp,url=self.page.url,heading=heading.inner_text(),observed_at=datetime.now(timezone.utc).isoformat(),
            text=dict(path=str(text_path),sha256=file_hash(text_path)),screenshot=dict(path=str(screenshot),sha256=file_hash(screenshot)))
        validate_receipt(self.packet,receipt,self.root)
        return receipt

    def submit(self,attempt):
        self.blockers()
        if self.used_attempts:raise ExecutionError('never_repeat_submit')
        self.used_attempts.add(attempt);self.record_network=True
        self.page.get_by_role('button',name='Submit application',exact=True).click()
        try:self.page.wait_for_url(re.compile(r'/jobs/'+self.packet['identity']['job_id']+r'/confirmation(?:\?|$)'),timeout=6000)
        except Exception:return {'outcome':'uncertain','takeover_required':True}
        receipt=self.detect_confirmation()
        return {'receipt':receipt} if receipt else {'outcome':'uncertain'}

    def reconcile(self):
        # Observe the retained page only. Navigating to a guessable confirmation
        # URL is not evidence that this application was submitted.
        receipt=self.detect_confirmation()
        return {'receipt':receipt} if receipt else {'outcome':'uncertain'}

    def execute(self,req):
        op=req['operation']
        if op=='open':
            self.page.goto(self.packet['url'],wait_until='load',timeout=20000);self.blockers();return {'page':'application'}
        if op=='set':return self.set_field(req['key'],req['answer'])
        if op=='upload':return self.upload(req['key'],req['document'])
        if op=='inspect_review':return self.inspect_review()
        if op=='update_packet':
            self.packet=req['packet'];return {'updated':True}
        if op=='submit':return self.submit(req['attempt_id'])
        if op=='reconcile':return self.reconcile()
        raise ExecutionError('unknown_operation')
