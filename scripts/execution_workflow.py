"""Durable supervisor context for real applications; no browser or submission calls."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import uuid
from urllib.parse import urlparse

import application_worker as worker


BLOCKER_KINDS = {'user_answer', 'document', 'account_access', 'browser_control',
                 'eligibility', 'application_history', 'site_error'}
STAGES = {'account', 'information', 'experience', 'questions', 'documents', 'review'}
STATUSES = {'in_progress', 'needs_input', 'blocked', 'ready_for_review'}


def requisition(spec):
    if spec.get('requisition_id'):
        return str(spec['requisition_id'])
    # Use the original reviewed posting, never a redirect to a different role.
    path = urlparse(spec.get('original_url', spec['url'])).path
    parts = re.findall(r'J\d{6,}|\d{10,}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', path, re.I)
    return parts[-1] if parts else None


def normalized(text):
    return re.sub(r'[^a-z0-9]', '', text.lower())


class Workflow:
    def __init__(self, queue):
        self.q, self.db = queue, queue.db
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS reusable_answers (
                scope TEXT NOT NULL, key TEXT NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY(scope, key));
            CREATE TABLE IF NOT EXISTS application_checkpoints (
                batch TEXT NOT NULL, slug TEXT NOT NULL, revision INTEGER NOT NULL,
                data TEXT NOT NULL, PRIMARY KEY(batch, slug));
            CREATE TABLE IF NOT EXISTS checkpoint_history (
                batch TEXT NOT NULL, slug TEXT NOT NULL, revision INTEGER NOT NULL,
                data TEXT NOT NULL, PRIMARY KEY(batch, slug, revision));
            CREATE TABLE IF NOT EXISTS workflow_focus (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), batch TEXT NOT NULL,
                slug TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS plan_answer_refs (
                batch TEXT NOT NULL, slug TEXT NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY(batch, slug));
            CREATE TABLE IF NOT EXISTS submission_receipts (
                batch TEXT NOT NULL, slug TEXT NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY(batch, slug));
            CREATE TABLE IF NOT EXISTS submission_history (
                id INTEGER PRIMARY KEY, batch TEXT NOT NULL, slug TEXT NOT NULL, data TEXT NOT NULL);
        ''')

    def scopes(self, slug):
        spec = json.loads(self.q.item(slug)['spec'])
        scopes = {'global', 'application:' + slug}
        if spec.get('company'):
            scopes.add('employer:' + spec['company'])
        return scopes

    def reference(self, raw, slug=None):
        if not isinstance(raw, dict) or set(raw) != {'scope', 'key'}:
            raise worker.WorkerError('Answer reference requires only scope and key')
        scope, key = raw['scope'], raw['key']
        if not isinstance(scope, str) or not (scope == 'global' or
                re.fullmatch(r'(employer|application):[^\n\r]{1,160}', scope)):
            raise worker.WorkerError('Use global, employer:<exact company>, or application:<slug> scope')
        if not isinstance(key, str) or not re.fullmatch(r'[a-z][a-z0-9_.-]{0,99}', key):
            raise worker.WorkerError('Answer key must be a short lowercase identifier')
        if slug is not None and scope not in self.scopes(slug):
            raise worker.WorkerError('Answer scope does not match this employer/application')
        return {'scope': scope, 'key': key}

    def answer(self, ref):
        row = self.db.execute('SELECT data FROM reusable_answers WHERE scope=? AND key=?',
                              (ref['scope'], ref['key'])).fetchone()
        return json.loads(row[0]) if row else None

    def save_answer(self, raw, replace=False):
        allowed = {'scope', 'key', 'question', 'kind', 'value', 'source'}
        if not isinstance(raw, dict) or set(raw) != allowed:
            raise worker.WorkerError('Answer requires scope, key, question, kind, value and source only; never store credentials')
        ref = self.reference({k: raw[k] for k in ('scope', 'key')})
        for k in ('question', 'source'):
            if not isinstance(raw[k], str) or not raw[k].strip():
                raise worker.WorkerError('Answer needs a question and verified source')
        if 'synthetic' in raw['source'].lower():
            raise worker.WorkerError('Synthetic answers cannot be saved for real applications')
        if re.search(r'password|passcode|one.time.code|secret|token', raw['key'] + ' ' + raw['question'], re.I):
            raise worker.WorkerError('Credentials belong in the browser, never in reusable answers')
        if raw['kind'] == 'checkbox':
            valid = isinstance(raw['value'], bool)
        else:
            valid = raw['kind'] in ('text', 'select') and isinstance(raw['value'], str) and bool(raw['value'].strip())
        if not valid:
            raise worker.WorkerError('Answer kind/value must be text, select or boolean checkbox')
        old = self.answer(ref)
        comparable = {k: old[k] for k in allowed} if old else None
        if comparable == raw:
            return dict(ref, unchanged=True)
        if old and not replace:
            raise worker.WorkerError('Answer changed; review and use --replace')
        data = dict(raw, verified_at=worker.yapply.utc_now())
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO reusable_answers VALUES (?,?,?)',
                            (ref['scope'], ref['key'], json.dumps(data)))
        return dict(ref, saved=True)  # Never echo the answer value.

    def resolve_plan(self, slug, raw):
        plan, refs = copy.deepcopy(raw), []
        for field in plan.get('fields', []):
            if 'answer_ref' not in field:
                continue
            if any(k in field for k in ('value', 'source', 'path')):
                raise worker.WorkerError('An answer_ref replaces value and source; do not supply both')
            ref = self.reference(field.pop('answer_ref'), slug)
            answer = self.answer(ref)
            if not answer:
                raise worker.WorkerError('Referenced answer is not verified yet')
            if answer['kind'] != field.get('kind'):
                raise worker.WorkerError('Answer kind does not match the observed control')
            field.update(value=answer['value'], source=answer['source'])
            refs.append(dict(ref, fingerprint=worker.digest(answer)))
        return plan, refs

    def pin_answers(self, slug, refs):
        self.db.execute('INSERT OR REPLACE INTO plan_answer_refs VALUES (?,?,?)',
                        (self.q.batch, slug, json.dumps(refs)))

    def answers_changed(self, slug):
        row = self.db.execute('SELECT data FROM plan_answer_refs WHERE batch=? AND slug=?',
                              (self.q.batch, slug)).fetchone()
        return bool(row and any(worker.digest(self.answer(ref)) != ref['fingerprint']
                               for ref in json.loads(row[0])))

    def focus(self):
        row = self.db.execute('SELECT batch,slug FROM workflow_focus WHERE singleton=1').fetchone()
        return {'batch': row[0], 'slug': row[1]} if row else None

    def claim(self, slug):
        if self.db.execute("SELECT 1 FROM batch_items WHERE state IN ('running','unknown') LIMIT 1").fetchone():
            raise worker.WorkerError('A worker is active; reconcile its receipt before selecting manual work')
        current = self.focus()
        if current and current != {'batch': self.q.batch, 'slug': slug}:
            raise worker.WorkerError('Another application is selected; checkpoint and release it first')
        self.db.execute('INSERT OR REPLACE INTO workflow_focus VALUES (1,?,?)', (self.q.batch, slug))

    def checkpoint(self, slug):
        row = self.db.execute('SELECT data FROM application_checkpoints WHERE batch=? AND slug=?',
                              (self.q.batch, slug)).fetchone()
        return json.loads(row[0]) if row else None

    def verify_identity(self, slug, observed):
        spec = json.loads(self.q.item(slug)['spec'])
        if not isinstance(observed, dict) or set(observed) != {'company', 'role', 'requisition_id'}:
            raise worker.WorkerError('Record observed company, role and requisition_id before editing a form')
        if any(not isinstance(v, str) or not v.strip() for v in observed.values()):
            raise worker.WorkerError('Observed identity values must be nonempty')
        if normalized(observed['company']) != normalized(spec.get('company', '')):
            raise worker.WorkerError('Employer does not match the selected application')
        expected = requisition(spec)
        if expected:
            if observed['requisition_id'] != expected:
                raise worker.WorkerError('Requisition does not match; do not rewrite the queue to match the browser')
        elif normalized(observed['role']) != normalized(spec.get('role', '')):
            raise worker.WorkerError('Role does not match the selected application')
        return observed

    def save_checkpoint(self, slug, raw):
        row = self.q.item(slug)
        if row['state'] in ('running', 'unknown', 'closed', 'excluded', 'submission_attempted',
                            'submission_outcome_uncertain', 'submission_confirmed'):
            raise worker.WorkerError('Resolve current application state before checkpointing')
        allowed = {'stage', 'status', 'url', 'page', 'tab_id', 'completed_fields', 'observed_at',
                   'resume_uploaded', 'required_questions_complete', 'blockers', 'evidence',
                   'identity', 'save_state'}
        if not isinstance(raw, dict) or set(raw) - allowed:
            raise worker.WorkerError('Checkpoint has unknown fields; store observations, never credentials or answer values')
        data = copy.deepcopy(raw)
        self.verify_identity(slug, data.get('identity'))
        if data.get('save_state', 'observed_only') not in ('observed_only', 'server_saved'):
            raise worker.WorkerError('save_state is observed_only or server_saved, based on page evidence')
        data.setdefault('save_state', 'observed_only')
        if data.get('stage') not in STAGES or data.get('status') not in STATUSES:
            raise worker.WorkerError('Invalid application stage/status')
        worker.check_url(data.get('url', ''))
        # The supervisor must record a reviewed redirect using destination first.
        spec = json.loads(row['spec'])
        from urllib.parse import urlparse
        if urlparse(data['url']).netloc != urlparse(spec['url']).netloc:
            raise worker.WorkerError('Checkpoint host differs; review and record the destination first')
        for key in ('page', 'tab_id', 'observed_at'):
            if key in data and (not isinstance(data[key], str) or not data[key].strip()):
                raise worker.WorkerError('Page, tab_id and observed_at must be nonempty strings')
        for key in ('resume_uploaded', 'required_questions_complete'):
            if not isinstance(data.get(key), bool):
                raise worker.WorkerError('Checkpoint requires explicit document and question completion booleans')
        fields = data.get('completed_fields', [])
        if not isinstance(fields, list) or any(not isinstance(f, str) or not f.strip() for f in fields):
            raise worker.WorkerError('completed_fields contains labels only')
        blockers = data.get('blockers')
        if not isinstance(blockers, list):
            raise worker.WorkerError('Checkpoint requires an explicit blockers list')
        for blocker in blockers:
            if not isinstance(blocker, dict) or set(blocker) - {'kind', 'detail', 'answer_ref'}:
                raise worker.WorkerError('Invalid blocker fields')
            if blocker.get('kind') not in BLOCKER_KINDS or not isinstance(blocker.get('detail'), str) or not blocker['detail'].strip():
                raise worker.WorkerError('Blocker needs a specific kind and detail')
            if blocker['kind'] == 'user_answer':
                self.reference(blocker.get('answer_ref'), slug)
            elif 'answer_ref' in blocker:
                raise worker.WorkerError('Only user_answer blockers reference saved answers')
        if data['status'] in ('needs_input', 'blocked') and not blockers:
            raise worker.WorkerError('Blocked checkpoints need at least one explicit blocker')
        if data['status'] == 'ready_for_review' and (data['stage'] != 'review' or blockers or
                not data['resume_uploaded'] or not data['required_questions_complete']):
            raise worker.WorkerError('Application review requires the review page, uploaded resume and completed required questions')
        path = self.q.local_file(data.get('evidence', ''))
        data.update(evidence=str(path), evidence_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                    destination=spec['url'],
                    recorded_at=worker.yapply.utc_now(), submitted=False)
        old = self.checkpoint(slug)
        data['revision'] = old['revision'] + 1 if old else 1
        with self.db:
            self.claim(slug)
            self.db.execute('INSERT OR REPLACE INTO application_checkpoints VALUES (?,?,?,?)',
                            (self.q.batch, slug, data['revision'], json.dumps(data)))
            self.db.execute('INSERT INTO checkpoint_history VALUES (?,?,?,?)',
                            (self.q.batch, slug, data['revision'], json.dumps(data)))
            self.db.execute('UPDATE batch_items SET state=?,report=?,screened=1,plan_hash=NULL,run_id=NULL WHERE batch=? AND slug=?',
                            ('manual_in_progress' if data['status'] == 'in_progress' else 'workflow_paused',
                             json.dumps({'reason': 'application_checkpoint', 'revision': data['revision']}),
                             self.q.batch, slug))
        return self.resume(slug)

    def resume(self, slug, claim=False):
        row = self.q.item(slug)
        checkpoint = self.checkpoint(slug)
        if not checkpoint:
            raise worker.WorkerError('No checkpoint; inspect the saved form before recording progress')
        if claim:
            if row['state'] in ('closed', 'excluded', 'running', 'unknown'):
                raise worker.WorkerError('Resolve current application state before resuming')
            with self.db:
                self.claim(slug)
        problems = []
        try:
            self.verify_identity(slug, checkpoint.get('identity'))
        except worker.WorkerError:
            problems.append({'kind': 'local_state', 'detail': 'identity_requires_live_recheck'})
        if checkpoint['destination'] != json.loads(row['spec'])['url']:
            problems.append({'kind': 'local_state', 'detail': 'destination_changed_record_checkpoint'})
        try:
            guard = self.q.guard(json.loads(row['spec']))
            if guard:
                problems.append({'kind': 'local_state', 'detail': guard})
            evidence = self.q.local_file(checkpoint['evidence'])
            if hashlib.sha256(evidence.read_bytes()).hexdigest() != checkpoint['evidence_sha256']:
                problems.append({'kind': 'local_state', 'detail': 'checkpoint_evidence_changed'})
        except (OSError, ValueError):
            problems.append({'kind': 'local_state', 'detail': 'checkpoint_documents_or_tracker_unreadable'})
        known = []
        for blocker in checkpoint['blockers']:
            if blocker['kind'] == 'user_answer' and self.answer(blocker['answer_ref']):
                known.append(blocker['answer_ref'])
            else:
                problems.append(blocker)
        return {'state': 'resume_application', 'batch': self.q.batch, 'slug': slug,
                'application': json.loads(row['spec']), 'checkpoint': checkpoint,
                'blockers': problems, 'available_answers': known,
                'worker_state': row['state'], 'worker_report': json.loads(row['report']),
                'next_action': 'resolve_blockers' if problems else 'inspect_saved_page_and_continue',
                'submits': False}

    def release(self, slug):
        if self.focus() != {'batch': self.q.batch, 'slug': slug}:
            raise worker.WorkerError('Application is not selected')
        row = self.q.item(slug)
        if row['state'] in ('running', 'unknown', 'submission_attempted', 'submission_outcome_uncertain'):
            raise worker.WorkerError('Cannot release an active worker')
        with self.db:
            self.db.execute('DELETE FROM workflow_focus WHERE singleton=1')
            if row['state'] == 'manual_in_progress':
                self.db.execute('UPDATE batch_items SET state=? WHERE batch=? AND slug=?',
                                ('workflow_paused', self.q.batch, slug))
        return {'slug': slug, 'state': 'released', 'checkpoint_preserved': True}

    def questions(self):
        grouped = {}
        for row in self.q.rows():
            if row['state'] in ('closed', 'excluded'):
                continue
            checkpoint = self.checkpoint(row['slug'])
            for blocker in checkpoint['blockers'] if checkpoint else []:
                if blocker['kind'] != 'user_answer' or self.answer(blocker['answer_ref']):
                    continue
                ref = blocker['answer_ref']
                key = (ref['scope'], ref['key'])
                item = grouped.setdefault(key, dict(ref, questions=[], applications=[]))
                if blocker['detail'] not in item['questions']:
                    item['questions'].append(blocker['detail'])
                item['applications'].append(row['slug'])
        return {'questions': list(grouped.values()), 'submits': False}

    def submission(self, slug):
        row = self.db.execute('SELECT data FROM submission_receipts WHERE batch=? AND slug=?',
                              (self.q.batch, slug)).fetchone()
        return json.loads(row[0]) if row else None

    def record_submission(self, slug, raw):
        """Record browser observations. Never click Submit or infer success from a click."""
        allowed = {'state', 'attempt_id', 'authorization', 'evidence', 'confirmation', 'observed_at'}
        if not isinstance(raw, dict) or set(raw) - allowed:
            raise worker.WorkerError('Invalid submission receipt fields')
        state = raw.get('state')
        if state not in ('submission_attempted', 'submission_outcome_uncertain',
                         'submission_confirmed', 'submission_not_found'):
            raise worker.WorkerError('Invalid submission state')
        previous = self.submission(slug)
        if previous and previous['state'] == 'submission_confirmed':
            raise worker.WorkerError('Already confirmed; never submit again')
        checkpoint = self.checkpoint(slug)
        if not checkpoint or checkpoint['status'] != 'ready_for_review':
            raise worker.WorkerError('A complete application review is required before submission')
        if state == 'submission_attempted':
            if previous and previous['state'] != 'submission_not_found':
                raise worker.WorkerError('Previous submission outcome must be checked before retry')
            if self.resume(slug)['blockers']:
                raise worker.WorkerError('Resolve review evidence or document changes before submission')
            if not isinstance(raw.get('authorization'), str) or not raw['authorization'].strip():
                raise worker.WorkerError('Record explicit user submission authorization')
            attempt = str(uuid.uuid4())
        else:
            if not previous or raw.get('attempt_id') != previous['attempt_id']:
                raise worker.WorkerError('Outcome must reference the recorded submission attempt')
            attempt = previous['attempt_id']
        if state in ('submission_confirmed', 'submission_not_found') and (
                not isinstance(raw.get('confirmation'), str) or not raw['confirmation'].strip()):
            raise worker.WorkerError('Record the observed portal result or confirmation reference')
        path = self.q.local_file(raw.get('evidence', ''))
        data = dict(raw, attempt_id=attempt, evidence=str(path),
                    evidence_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                    recorded_at=worker.yapply.utc_now(), identity=checkpoint['identity'])
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO submission_receipts VALUES (?,?,?)',
                            (self.q.batch, slug, json.dumps(data)))
            self.db.execute('INSERT INTO submission_history(batch,slug,data) VALUES (?,?,?)',
                            (self.q.batch, slug, json.dumps(data)))
            self.db.execute('UPDATE batch_items SET state=?,report=? WHERE batch=? AND slug=?',
                            (state, json.dumps({'reason': 'submission_receipt', 'attempt_id': attempt}), self.q.batch, slug))
            if state == 'submission_confirmed':
                self.db.execute('DELETE FROM workflow_focus WHERE batch=? AND slug=?', (self.q.batch, slug))
        return data

    def sync_submission(self, slug):
        """Retryable projection: commit the receipt before updating either tracker."""
        receipt = self.submission(slug)
        if not receipt or receipt['state'] != 'submission_confirmed':
            raise worker.WorkerError('Only confirmed submissions can update trackers')
        path = self.q.local_file(receipt['evidence'])
        if hashlib.sha256(path.read_bytes()).hexdigest() != receipt['evidence_sha256']:
            raise worker.WorkerError('Submission evidence changed')
        updates = []
        for relative in ('.yapply/tracker.json', 'applications/tracker.json'):
            target = self.q.root / relative
            if not target.exists():
                continue
            data = worker.yapply.read_json(target)
            rows = data['applications']
            row = rows.get(slug) if isinstance(rows, dict) else next((r for r in rows if r['slug'] == slug), None)
            if row is None:
                raise worker.WorkerError('Missing tracker row; reconcile before syncing')
            if row.get('status') not in ('ready', 'prepared', 'applied'):
                raise worker.WorkerError('Tracker has later or conflicting progress; reconcile before syncing')
            row.update(status='applied', submission_receipt=receipt['attempt_id'],
                       applied_on=receipt.get('observed_at', receipt['recorded_at'])[:10])
            updates.append((target, data))
        for target, data in updates:
            worker.yapply.write_json(target, data)
        return {'slug': slug, 'state': 'submission_confirmed', 'trackers_synced': len(updates)}
