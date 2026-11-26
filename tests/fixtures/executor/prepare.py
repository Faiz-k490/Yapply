import sys,json
from pathlib import Path
import argparse
repo=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(repo/'scripts'))
from application_supervisor import Supervisor, sha
from yapply_execution.packet import seal
from yapply_execution.common import atomic_json
from reportlab.pdfgen import canvas
parser=argparse.ArgumentParser(description='Prepare a new isolated fictional browser test workspace.')
parser.add_argument('--root',type=Path,required=True)
root=parser.parse_args().root.resolve()
if root.exists() and any(root.iterdir()): raise SystemExit('Use a new empty fixture directory; existing runs are never reset.')
root.mkdir(parents=True,exist_ok=True)
(root/'.yapply/execution').mkdir(parents=True,exist_ok=True)
atomic_json(root/'master.json',{'experience':['Fictional Labs']})
atomic_json(root/'.yapply/profile.json',{'identity':{'name':'Example Candidate','email':'candidate@example.test'},'facts':[]})
atomic_json(root/'.yapply/execution/operating-policy.json',{'master_profile':'master.json','master_profile_sha256':sha(root/'master.json')})
apps=[]
for family in ['greenhouse','ashby','lever','workday']:
 folder=root/family;folder.mkdir(exist_ok=True)
 for name in ['resume','cover_letter']:
  c=canvas.Canvas(str(folder/(name+'.pdf')));c.drawString(70,750,'FICTIONAL LOCAL TEST — '+family+' '+name);c.save()
 (folder/'posting.txt').write_text('Fictional '+family+' internship')
 (folder/'plan.json').write_text(json.dumps({'rationale':'Fictional '+family+' packet from synthetic source'}))
 item={'slug':family,'company':'Fictional Employer','role':'Intern','requisition':family,'ats':family,'url':'http://127.0.0.1:8766/'+family+'.html',
       'posting':str(folder/'posting.txt'),'documents':{k:str(folder/(k+'.pdf')) for k in ['resume','cover_letter']}}
 review=dict(identity_verified=True,claims_supported=True,resume_role_specific=True,letter_role_specific=True,visual_review_passed=True,eligibility_verified=True,
             rationale='Fixture review only',master_profile='master.json',tailoring_plan=str(folder/'plan.json'),claim_sources=[str(root/'master.json')])
 seal(root,item,review,folder/'packet.json');item['packet']=str(folder/'packet.json');apps.append(item)
s=Supervisor(root,'local-fixtures',owner='local-fixture-host')
s.init({'applications':apps,'authorization':'Local fictional fixture submissions only; no employer applications.'})
s.enable({'source':'User authorized testing fixes locally while real applications remain paused.','explicit_resume':True})
print(root)
