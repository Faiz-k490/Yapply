"""Public GET-only intake. No browser, account, or employer submission APIs."""
from datetime import datetime, timezone
import html
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from ..state import ExecutionError, file_hash
from .greenhouse_packet import BOARD_HOSTS
from ..answer_resolver import read_answers, resolve as resolve_answer


def fetch(url):
    request=Request(url,headers={'User-Agent':'Yapply/0.4.3','Accept':'application/json,text/html'})
    try:
        with urlopen(request,timeout=20) as response:
            if response.status!=200:raise ExecutionError('posting_unavailable')
            body=response.read(4_000_001)
            if len(body)>4_000_000:raise ExecutionError('posting_response_too_large')
            return body.decode('utf-8')
    except HTTPError as exc:
        raise ExecutionError('posting_closed' if exc.code in (404,410) else 'posting_fetch_failed') from exc


def resolve_destination(url, getter=fetch):
    u=urlsplit(url)
    if u.scheme!='https' or u.username:raise ExecutionError('https_public_posting_required')
    match=re.fullmatch(r'/([^/]+)/jobs/(\d+)/?',u.path)
    if u.hostname in BOARD_HOSTS and match:
        return match.group(1),match.group(2)
    query=parse_qs(u.query);jid=query.get('gh_jid',[None])[0]
    if not jid or not jid.isdigit():raise ExecutionError('greenhouse_board_and_job_required')
    # Unlike describe._greenhouse, custom company pages do not contain a board
    # token in the input URL. Resolve only an explicitly embedded board URL.
    body=html.unescape(getter(url)).replace('\\/','/')
    tokens=set()
    for host,board,job in re.findall(r'https://(job-boards\.greenhouse\.io|boards\.greenhouse\.io)/([\w-]+)/jobs/(\d+)',body):
        if job==jid:tokens.add(board)
    for board in re.findall(r'(?:boards\.greenhouse\.io|job-boards\.greenhouse\.io)/embed/job_app\?[^"\s<>]*?for=([\w-]+)',body):tokens.add(board)
    for board in re.findall(r'(?:boards\.greenhouse\.io|job-boards\.greenhouse\.io)/embed/job_board\?for=([\w-]+)',body):tokens.add(board)
    if len(tokens)!=1:raise ExecutionError('ambiguous_or_missing_greenhouse_board')
    return tokens.pop(),jid


def exact_option(value, options):
    if value not in options:raise ExecutionError('exact_option_required')
    return value


def normalized_question(value):
    return ' '.join(value.strip().split()).casefold()


def inspect(workspace,slug,getter=fetch):
    workspace=Path(workspace).resolve()
    if not re.fullmatch('[a-z0-9]+(?:-[a-z0-9]+)*',slug):raise ExecutionError('invalid_slug')
    base=workspace/'.yapply/applications'/slug
    job=json.loads((base/'job.json').read_text())
    board,jid=resolve_destination(job['url'],getter)
    api=f'https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{jid}?questions=true'
    posting=json.loads(getter(api))
    if str(posting.get('id'))!=jid or not posting.get('questions'):
        raise ExecutionError('posting_identity_or_questions_missing')
    company_name=posting.get('company_name','')
    known_aliases={('doordashusa','DoorDash'): 'DoorDash USA'}
    if (normalized_question(company_name)!=normalized_question(job['company'])
            and known_aliases.get((board,job['company']))!=company_name):
        raise ExecutionError('posting_company_changed_review_identity')
    profile_path=workspace/'.yapply/profile.json';profile=json.loads(profile_path.read_text())
    identity=profile['identity'];stored=read_answers(workspace,slug,job['company'])
    basic={'first_name':(identity['name'].split()[0],'identity.name'),
           'last_name':(' '.join(identity['name'].split()[1:]),'identity.name'),
           'email':(identity.get('email'),'identity.email'),'phone':(identity.get('phone'),'identity.phone'),
           'location':(identity.get('location'),'identity.location')}
    # Identity fields are structural profile facts. No work-authorization or
    # employer-history answer is inferred from visa status or another employer.
    documents={};answers={};missing=[]
    questions=list(posting['questions'])+list(posting.get('location_questions') or [])
    observed=workspace/'.yapply/execution/v2-live'/(slug+'-observed-controls.json')
    if observed.is_file():
        known={f['name'] for q in questions for f in q.get('fields',[])}
        for control in json.loads(observed.read_text()):
            key=control['id'] or control['name']
            if key in known:continue
            field_type='multi_value_single_select' if control['role']=='combobox' or control['type']=='select-one' else 'input_text'
            questions.append(dict(label=control['label'],required=control['required'],fields=[dict(name=key,type=field_type,values=[{'label':x} for x in control['options']])]))
    demographic=posting.get('demographic_questions') or {}
    if isinstance(demographic,dict):
        for q in demographic.get('questions',[]):
            questions.append(dict(label=q.get('name',q.get('label')), required=q.get('required',False),demographic=True,
                                  fields=[dict(name='demographic_question_'+str(q['id']),type='multi_value_single_select',
                                               values=[{'label':v.get('label',v.get('name'))} for v in q.get('answer_options',[])])]))
    for q in questions:
        label=q['label'];fields=q.get('fields',[])
        files=[f for f in fields if f['type']=='input_file']
        if files:
            f=files[0];kind=f['name'];path=base/'output'/('resume.pdf' if kind=='resume' else 'cover_letter.pdf')
            if kind not in ('resume','cover_letter'):
                missing.append(dict(label=label,reason='unsupported_document'));continue
            if path.is_file():documents[kind]=dict(path=str(path),sha256=file_hash(path),label=label,field=f['name'])
            elif q.get('required'):missing.append(dict(label=label,reason='missing_document'))
            continue
        for f in fields:
            if f['type']=='input_hidden':continue  # Geocoding outputs are not applicant questions.
            key=f['name'];options=[v['label'] for v in f.get('values',[])]
            kind={'input_text':'text','textarea':'text','multi_value_single_select':'select','multi_value_multi_select':'multiselect'}.get(f['type'])
            if not kind:
                missing.append(dict(label=label,reason='unsupported_control',type=f['type']));continue
            is_demo=q.get('demographic',False) or key in ('gender','race','veteran_status','disability_status')
            value=None;source={'type':'omitted','ref':'optional-unanswered'}
            if not is_demo:
                question=dict(label=label,kind=kind,required=bool(q.get('required')),options=options)
                try:
                    found=resolve_answer(question,stored,slug)
                except ExecutionError as exc:
                    missing.append(dict(label=label,key=key,reason=str(exc),options=options))
                    found=None
                if found:value,source=found
                elif key in basic and basic[key][0]:
                    value,ref=basic[key];source=dict(type='profile',ref=ref,file=str(profile_path),sha256=file_hash(profile_path))
                else:
                    links=identity.get('links',{})
                    lookup={'linkedin profile':'linkedin','linkedin':'linkedin','github':'github','website':'portfolio'}.get(normalized_question(label))
                    if lookup and isinstance(links,dict) and links.get(lookup):
                        value=links[lookup];source=dict(type='profile',ref='identity.links.'+lookup,file=str(profile_path),sha256=file_hash(profile_path))
                    elif lookup and isinstance(links,list):
                        hosts={'linkedin':{'linkedin.com','www.linkedin.com'},'github':{'github.com','www.github.com'}}
                        hits=[(i,link) for i,link in enumerate(links) if urlsplit(link).hostname in hosts.get(lookup,set())]
                        if len(hits)==1:
                            i,value=hits[0];source=dict(type='profile',ref='identity.links.'+str(i),file=str(profile_path),sha256=file_hash(profile_path))
            if value is not None and options:
                try:
                    for v in value if isinstance(value,list) else [value]:exact_option(v,options)
                except ExecutionError:
                    missing.append(dict(label=label,key=key,reason='saved_answer_not_exact_option',options=options));value=None
            if value is None and q.get('required') and not is_demo:
                if not any(x.get('key')==key for x in missing):missing.append(dict(label=label,key=key,reason='missing_verified_fact',options=options))
            answers[key]=dict(label=label,kind=kind,value=value,source=source,required=bool(q.get('required')),options=options,demographic=is_demo)
    for requirement in posting.get('data_compliance') or []:
        if any(requirement.get(k) for k in ('requires_consent','requires_processing_consent','requires_retention_consent','demographic_data_consent_applies')):
            missing.append(dict(label='Data processing/retention consent',reason='declaration_needs_explicit_mapping'))
    return dict(schema_version=1,environment='live',slug=slug,workspace=str(workspace),
                identity=dict(company=company_name,role=posting['title'],board=board,job_id=jid),
                url=f'https://job-boards.greenhouse.io/{board}/jobs/{jid}',answers=answers,documents=documents,
                missing=missing,posting=dict(api_url=api,observed_at=datetime.now(timezone.utc).isoformat(),
                                            title=posting['title'],original_url=job['url']))
