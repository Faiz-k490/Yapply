import sys,json
from pathlib import Path
import argparse
sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'scripts'))
from yapply_execution.profile_answers import ProfileAnswers
from application_supervisor import Supervisor
parser=argparse.ArgumentParser(description='Advance only an isolated fictional browser test ledger.')
parser.add_argument('--root',type=Path,required=True);parser.add_argument('command',choices=['select','attempt','confirm']);parser.add_argument('slug',choices=['greenhouse','ashby','lever','workday']);parser.add_argument('--next',dest='next_slug',choices=['greenhouse','ashby','lever','workday'])
a=parser.parse_args();r=a.root.resolve();command,slug=a.command,a.slug
assert json.loads((r/'.yapply/profile.json').read_text())['identity']['email']=='candidate@example.test'
s=Supervisor(r,'local-fixtures',owner='local-fixture-host');f=r/slug;i=next(x for x in s.status()['applications'] if x['slug']==slug)
assert i['url']=='http://127.0.0.1:8766/'+slug+'.html'
if command=='select':
 s.change(slug,'select',{});(r/'gates.json').write_text(json.dumps([s.change(slug,'gate',{}) for _ in range(7)]));print(slug+' selected with seven immediate fixture action gates.');raise SystemExit(0)
if command=='attempt':
 observed=json.loads((f/'review.txt').read_text())['page'];assert observed['url']==i['url'];assert not any(x['invalid'] for x in observed['fields'])
 filenames=[name for field in observed['fields'] for name in field['files']];assert filenames==['resume.pdf','cover_letter.pdf']
 s.change(slug,'review',dict(company=i['company'],requisition=i['requisition'],url=i['url'],required_complete=True,upload_verified=True,source_verified=True,values_verified=True,documents=i['documents'],packet=i['packet'],observed_filenames=filenames,cover_letter_field='present',evidence=str(f/'review.txt'),answer_snapshot=ProfileAnswers(r).compile()['path']))
 a=s.change(slug,'attempt',{});c=s.change(slug,'consume',{'attempt_id':a['attempt_id']});(r/'click.json').write_text(json.dumps({'attempt':a,'consumed':c}));print(slug+': one fictional click reserved.')
else:
 text=(f/'confirmation.txt').read_text();assert 'Application submitted — synthetic receipt' in text
 s.change(slug,'confirm',dict(attempt_id=i['attempt_id'],confirmation='Application submitted — synthetic receipt',url=i['url'],evidence=str(f/'confirmation.txt')))
 if a.next_slug:
  next_slug=a.next_slug;s.change(next_slug,'select',{});(r/'gates.json').write_text(json.dumps([s.change(next_slug,'gate',{}) for _ in range(7)]));print(slug+' confirmed; '+next_slug+' selected.')
 else: print(json.dumps(s.report(),indent=2))
