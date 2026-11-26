"""Create an isolated fictional workspace for CUA + actual supervisor replay.

No real workspace arguments are accepted. The new directory is under the OS
temporary directory; enabling this fictional ledger cannot resume a user's run.
"""
import json
from pathlib import Path
import shutil
import sys
import tempfile

SOURCE = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(SOURCE / 'scripts'))
from application_supervisor import Supervisor, sha
from yapply_execution.packet import reuse
from yapply_execution.profile_answers import ProfileAnswers


def setup():
    root = Path(tempfile.mkdtemp(prefix='yapply-supervisor-replay-')).resolve()
    (root / '.fictional-replay').write_text('Synthetic local test only\n')
    base = root / '.yapply/execution'
    (base / 'answers').mkdir(parents=True)
    master = root / 'master.json'
    master.write_text(json.dumps({'sections': [{'type': 'education', 'entries': [{
        'title': 'Example University — Example City, AL',
        'subtitle': 'B.S. in Computer Science · GPA 3.68', 'date': 'Expected May 2028'}]}],
        '_application_facts': {'degree_start_month': 'August', 'degree_start_year': 2025}}))
    (root / '.yapply/profile.json').write_text(json.dumps({'identity': {
        'name': 'Alex Example', 'email': 'alex@example.test', 'phone': '2055550123',
        'address': {'city': 'Example City', 'country': 'US'}},
        'facts': [{'id':'education-current','category':'education',
                   'statement':'Computer Science sophomore at Example University.'}]}))
    (base / 'operating-policy.json').write_text(json.dumps({
        'execution_strategy':'saved-only', 'execution_paused':True,
        'master_profile':'master.json', 'master_profile_sha256':sha(master)}))
    (base / 'answers/availability.json').write_text(json.dumps({
        'key':'availability.summer_2027_window','scope':'global','kind':'text',
        'question':'Which twelve-week window can you commit to?',
        'constraints':{'period':'summer_2027'},
        'value':'May–August 2027; available full-time for 12 weeks. Exact start and end dates not specified.',
        'source':'Explicitly fictional fixture fact'}))
    documents = {}
    for kind, name in [('resume','synthetic-resume.pdf'),('cover_letter','synthetic-cover-letter.pdf')]:
        target=root/name
        shutil.copy2(Path(__file__).with_name('synthetic-resume.pdf'),target)
        documents[kind]=str(target)
    catalog=root/'output/role-library/catalog.json';catalog.parent.mkdir(parents=True)
    catalog.write_text(json.dumps({'families':{'swe':{'variants':{'default':documents}}},
        'output_hashes':{path:sha(path) for path in documents.values()}}))
    app={'slug':'scale-synthetic','company':'Synthetic Example','role':'Synthetic Scale field replay',
         'requisition':'scale-synthetic','url':'http://127.0.0.1:8766/scale-replay.html','family':'swe'}
    supervisor=Supervisor(root,'local-replay','fixture-owner')
    supervisor.enable({'source':'Explicitly fictional isolated test','explicit_resume':True})
    supervisor.init({'authorization':'Fictional localhost submission only','applications':[app]})
    packet=root/'saved-packet.json';reuse(root,app,packet)
    snapshot=ProfileAnswers(root).compile()['path']
    page=json.loads(Path(__file__).with_name('scale-ai-fields.json').read_text())
    page.update(url=app['url'],headings=[app['role']])
    resolution=ProfileAnswers(root,snapshot).resolve_page(page,app['slug'],app['company'],
        {'jurisdiction':'US','timeframe':'summer_2027'})
    assert resolution['disposition']=='fill' and not resolution['unresolved']
    inputs={'application':app,'documents':documents,'packet':str(packet),'snapshot':snapshot,'root':str(root)}
    (root/'inputs.json').write_text(json.dumps(inputs,indent=2))
    (root/'inputs.mjs').write_text('export const inputs = '+json.dumps(inputs)+';\nexport const resolution = '+json.dumps(resolution)+';\n')
    print(json.dumps({'root':str(root),'required_resolved':sum(f['required'] for f in page['fields']),
                      'answers':len(resolution['answers']),'live_workspace_touched':False}))


if __name__ == '__main__':
    setup()
