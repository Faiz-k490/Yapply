"""Single selected live application, isolated from synthetic data and legacy execution."""
from dataclasses import dataclass
from pathlib import Path
import json
import sqlite3
from urllib.parse import urlsplit, parse_qs
from .state import ExecutionError, State, atomic_json, file_hash
from .adapters.greenhouse_intake import inspect


@dataclass
class LivePortal:
    packet: dict
    environment: str = 'live'
    nonce: str = ''

    @property
    def origin(self):
        u=urlsplit(self.packet['url']);return u.scheme+'://'+u.netloc


def rows(data):
    return data['applications'] if isinstance(data['applications'],dict) else {r['slug']:r for r in data['applications']}


def preflight(workspace,slug):
    workspace=Path(workspace).resolve()
    for relative in ('applications/tracker.json','.yapply/tracker.json'):
        data=json.loads((workspace/relative).read_text());row=rows(data).get(slug)
        if not row or row['status'] not in ('prepared','ready','saved'):
            raise ExecutionError('application_not_in_unsubmitted_backlog')
    db=workspace/'.yapply/execution/control.sqlite3'
    if db.exists():
        with sqlite3.connect(f'file:{db}?mode=ro',uri=True) as c:
            if c.execute("SELECT 1 FROM commands WHERE state IN ('prepared','running')").fetchone():
                raise ExecutionError('reconcile_legacy_command_first')


def initialize_live(workspace,slug):
    workspace=Path(workspace).resolve();preflight(workspace,slug)
    packet=inspect(workspace,slug)
    # A second build/alias must not bypass an existing submitted application.
    for relative in ('applications/tracker.json','.yapply/tracker.json'):
        for other,row in rows(json.loads((workspace/relative).read_text())).items():
            if row.get('status') not in ('applied','interviewing','offer','accepted','rejected'):continue
            path=workspace/'.yapply/applications'/other/'job.json'
            if not path.is_file():continue
            previous=json.loads(path.read_text());u=urlsplit(previous.get('url',''))
            same=u.path.rstrip('/')==urlsplit(packet['url']).path and u.hostname in ('boards.greenhouse.io','job-boards.greenhouse.io')
            embedded=(parse_qs(u.query).get('gh_jid')==[packet['identity']['job_id']] and previous.get('company') in (packet['identity']['company'],json.loads((workspace/'.yapply/applications'/slug/'job.json').read_text())['company']))
            if same or embedded:raise ExecutionError('already_applied_alias:'+other)
    root=workspace/'.yapply/execution/v2-live';root.mkdir(parents=True,exist_ok=True,mode=0o700)
    atomic_json(root/(slug+'-intake.json'),packet)
    if packet['missing']:return root,packet
    state=State(root);state.put(slug,packet)
    return root,packet


def project_live(packet,receipt,attempt):
    workspace=Path(packet['workspace']);slug=packet['slug']
    evidence=json.loads(attempt['evidence']);evidence_path=Path(evidence['path'])
    if file_hash(evidence_path)!=evidence['sha256']:raise ExecutionError('confirmation_evidence_changed')
    updates=[]
    for relative in ('applications/tracker.json','.yapply/tracker.json'):
        target=workspace/relative;data=json.loads(target.read_text());row=rows(data).get(slug)
        if not row or row['status'] not in ('prepared','ready','saved','applied'):
            raise ExecutionError('tracker_has_conflicting_or_later_progress')
        if row.get('submission_receipt') not in (None,attempt['id']):
            raise ExecutionError('tracker_receipt_conflict')
        backup=evidence_path.parent/('before-submission-'+attempt['id']+'-'+('pipeline' if relative.startswith('applications') else 'yapply')+'.json')
        if not backup.exists():atomic_json(backup,data)
        row.update(status='applied',applied_on=receipt['observed_at'][:10],submission_receipt=attempt['id'],submission_evidence=str(evidence_path))
        updates.append((target,data))
    for target,data in updates:atomic_json(target,data)
    return {'trackers_synced':len(updates)}
