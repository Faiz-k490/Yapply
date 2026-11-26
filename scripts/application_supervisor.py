#!/usr/bin/env python3
"""One durable sequential run ledger; browser actions remain in supported host tools.

SQLite is authoritative. Legacy pilot JSON is imported once and retained as an
export. active.json is only a projection, never a lock or a lease to steal.
"""
import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
from statistics import median
import uuid
from urllib.parse import parse_qsl, urlparse

from yapply_execution.common import atomic_json, file_hash as sha, ExecutionError
from yapply_execution.identity import identities, tracker_rows, prior_queue_rows
from yapply_execution.packet import pin, verify, unchanged, seal, reuse
from yapply_execution.profile_answers import ProfileAnswers

def same_destination(expected, actual, confirmation=False):
    """Match the job, not merely its host; preserve query-based requisitions."""
    old, new = urlparse(expected), urlparse(actual)
    try:
        same_origin = (old.scheme, old.hostname, old.port) == (new.scheme, new.hostname, new.port)
        alias = ({old.hostname, new.hostname} == {'boards.greenhouse.io', 'job-boards.greenhouse.io'}
                 and old.scheme == new.scheme == 'https' and not old.port and not new.port)
    except ValueError:
        return False
    if not old.hostname or not new.hostname or old.username or new.username or old.password or new.password:
        return False
    if not same_origin and not alias:
        return False

    def job_query(parsed):
        redundant_gh = re.fullmatch(r'/[^/]+/jobs/(\d+)(?:/(?:confirmation|thanks|thank-you))?/?', parsed.path)
        return sorted((k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
                      if not k.startswith('utm_') and k not in {'gh_src', 'source', 'src', 'ref'}
                      and not (k == 'gh_jid' and redundant_gh and v == redundant_gh.group(1)))

    # Observed Microsoft Careers transition retains the exact numeric posting ID.
    ms_job = re.fullmatch(r'/careers/job/(\d+)', old.path.rstrip('/'))
    if same_origin and old.hostname == 'apply.careers.microsoft.com' and ms_job and new.path.rstrip('/') == '/careers/apply':
        return job_query(new) == [('pid', ms_job[1])] and not old.fragment and not new.fragment
    if job_query(old) != job_query(new):
        return False
    path = old.path.rstrip('/')
    if alias:
        return bool(re.fullmatch(r'/[^/]+/jobs/\d+', path)) and new.path.rstrip('/') == path + ('/confirmation' if confirmation else '')
    allowed_paths = {path}
    if old.hostname.endswith('.myworkdayjobs.com') and '/job/' in path:
        # Workday inserts its observed English locale before the same tenant
        # and full job path. Never match on a requisition substring alone.
        base = re.sub(r'^/en-US(?=/)', '', path)
        for prefix in ('', '/en-US'):
            for suffix in ('', '/apply', '/apply/applyManually', '/apply/useMyLastApplication'):
                allowed_paths.add(prefix + base + suffix)
    if confirmation:
        allowed_paths.update(path + suffix for suffix in ('/confirmation', '/thanks', '/thank-you'))
    return new.path.rstrip('/') in allowed_paths and old.fragment == new.fragment


KINDS = {'needs_login', 'needs_account', 'captcha', 'email_code', 'binding_terms',
         'unknown_question', 'validation', 'portal_broken', 'posting_closed', 'budget', 'interrupted'}
TERMINAL = {'submission_confirmed', 'blocked', 'submission_outcome_uncertain'}


def now():
    return datetime.now(timezone.utc).isoformat()


def elapsed(start, end=None):
    return max(0, (datetime.fromisoformat(end or now()) - datetime.fromisoformat(start)).total_seconds()) if start else 0


def retire_blocker(item):
    old = {k: item.pop(k) for k in ('blocker', 'reason', 'evidence', 'block_kind', 'needs_user') if k in item}
    if old:
        item.setdefault('resolved_blockers', []).append(dict(old, resolved_at=now()))


class Supervisor:
    def __init__(self, root, pilot, owner=None):
        self.root = Path(root).resolve()
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,99}', pilot):
            raise ValueError('invalid_pilot_name')
        self.pilot, self.owner = pilot, owner
        self.execution = self.root / '.yapply/execution'
        policy_path = self.execution / 'operating-policy.json'
        policy = json.loads(policy_path.read_text()) if policy_path.exists() else {}
        self.saved_only = policy.get('execution_strategy', 'saved-only') == 'saved-only'
        self.max_calls, self.max_seconds = (20, 180) if self.saved_only else (40, 600)
        self.base = self.execution / 'pilots' / pilot
        self.base.mkdir(parents=True, exist_ok=True)
        self.path = self.base / 'state.json'
        self.dbpath = self.execution / 'runs.sqlite3'
        with self.db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS attempts (identity TEXT PRIMARY KEY, run TEXT, slug TEXT, attempt_id TEXT);''')
            # All legacy runs are imported together so a second run cannot miss an
            # unresolved attempt in an older pilot. No expiry-based recovery.
            db.execute('BEGIN IMMEDIATE')
            for path in sorted((self.execution / 'pilots').glob('*/state.json')):
                if db.execute('SELECT 1 FROM runs WHERE id=?', (path.parent.name,)).fetchone():
                    continue
                data = json.loads(path.read_text())
                db.execute('INSERT INTO runs VALUES (?,?)', (path.parent.name, json.dumps(data)))
                for item in data.get('applications', []):
                    if item.get('attempt_id'):
                        for key in identities(item):
                            db.execute('INSERT OR IGNORE INTO attempts VALUES (?,?,?,?)',
                                       (key, path.parent.name, item['slug'], item['attempt_id']))
            for item, path in prior_queue_rows(self.root):
                for key in identities(item):
                    db.execute('INSERT OR IGNORE INTO attempts VALUES (?,?,?,?)',
                               (key, 'legacy-queue:' + path.parent.name, item.get('slug', ''),
                                item.get('attempt_id') or 'legacy-queue:' + str(item.get('id', 'unknown'))))
            db.commit()
        self.dbpath.chmod(0o600)

    @contextmanager
    def db(self):
        db = sqlite3.connect(str(self.dbpath), timeout=10)
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    def getmeta(db, key, default=None):
        row = db.execute('SELECT payload FROM meta WHERE key=?', (key,)).fetchone()
        return json.loads(row[0]) if row else default

    @staticmethod
    def setmeta(db, key, value):
        db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', (key, json.dumps(value)))

    def control(self, db):
        disk = self.execution / 'control.json'
        external = json.loads(disk.read_text()) if disk.exists() else {'paused': True, 'reason': 'execution_not_enabled'}
        stored = self.getmeta(db, 'control', {'paused': True, 'reason': 'execution_not_enabled'})
        # Either store can stop work; resuming requires explicitly clearing both.
        return external if external.get('paused', True) else stored

    @contextmanager
    def transaction(self):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT payload FROM runs WHERE id=?', (self.pilot,)).fetchone()
            data = json.loads(row[0]) if row else {}
            try:
                yield db, data
                db.execute('INSERT OR REPLACE INTO runs VALUES (?,?)', (self.pilot, json.dumps(data)))
                db.commit()
            except BaseException:
                db.rollback()
                raise
            # Projections are repairable by sync/status; they cannot grant a click.
            atomic_json(self.path, data)
            atomic_json(self.execution / 'active.json', self.getmeta(db, 'active'))

    def evidence(self, path):
        return pin(self.root, path)

    def all_runs(self, db):
        return [(r, json.loads(raw)) for r, raw in db.execute('SELECT id,payload FROM runs')]

    def duplicate(self, db, item, include_reserved=False):
        wanted = identities(item)
        for row, _ in tracker_rows(self.root):
            if row.get('status') in ('applied', 'interviewing', 'interview', 'offer', 'rejected') and wanted & identities(row):
                raise ValueError('already_applied')
        for run, data in self.all_runs(db):
            for row in data.get('applications', []):
                if run == self.pilot and row['slug'] == item['slug']:
                    continue
                if wanted & identities(row) and (row.get('attempt_id') or row.get('state') == 'submission_confirmed'):
                    raise ValueError('already_attempted_reconcile_instead')
                if include_reserved and wanted & identities(row) and row.get('state') not in TERMINAL:
                    raise ValueError('application_reserved_in_another_run')
        for key in wanted:
            if db.execute('SELECT 1 FROM attempts WHERE identity=?', (key,)).fetchone():
                raise ValueError('already_attempted_reconcile_instead')

    def init(self, manifest):
        entries = manifest['applications']
        if not 1 <= len(entries) <= 20 or len({e['slug'] for e in entries}) != len(entries):
            raise ValueError('run_requires_one_to_twenty_unique_applications')
        seen = set()
        with self.transaction() as (db, data):
            if data:
                raise ValueError('pilot_already_exists_resume_it')
            for entry in entries:
                if not all(entry.get(k) for k in ('slug', 'company', 'role', 'requisition', 'url')):
                    raise ValueError('application_identity_required')
                if seen & identities(entry):
                    raise ValueError('duplicate_manifest_identity')
                seen |= identities(entry)
                self.duplicate(db, entry, include_reserved=True)
            data.update(schema_version=2, status='running', created_at=now(), active=None,
                        authorization=manifest.get('authorization'), history=[],
                        applications=[dict(e, state='pending', recoveries=0, tool_calls=0,
                                           browser_seconds=0, preparation_seconds=e.get('preparation_seconds', 0),
                                           user_handoffs=0) for e in entries])
        return self.status()

    def status(self):
        with self.db() as db:
            row = db.execute('SELECT payload FROM runs WHERE id=?', (self.pilot,)).fetchone()
            if not row:
                raise ValueError('unknown_run')
            data = json.loads(row[0])
            return dict(data, paused=self.control(db).get('paused', True),
                        counts=dict(Counter(x['state'] for x in data['applications'])))

    def pause(self, reason):
        if not reason:
            raise ValueError('pause_reason_required')
        value = dict(paused=True, reason=reason, at=now())
        # Disk first: even a crash before the DB commit leaves execution stopped.
        atomic_json(self.execution / 'control.json', value)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE'); self.setmeta(db, 'control', value); db.commit()
        policy = self.execution / 'operating-policy.json'
        if policy.is_file():
            data = json.loads(policy.read_text()); data['execution_paused'] = True; atomic_json(policy, data)
        return value

    def enable(self, authorization):
        if not authorization or not authorization.get('source') or not authorization.get('explicit_resume'):
            raise ValueError('explicit_user_resume_required')
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if self.getmeta(db, 'active') or any(d.get('active') for _, d in self.all_runs(db)):
                raise ValueError('reconcile_active_owner_before_resuming')
            value = dict(paused=False, authorization=authorization, at=now())
            self.setmeta(db, 'control', value); db.commit()
            atomic_json(self.execution / 'control.json', value)
            policy = self.execution / 'operating-policy.json'
            if policy.is_file():
                data = json.loads(policy.read_text()); data['execution_paused'] = False; atomic_json(policy, data)
        return value

    def guard(self, db, data, item, budget=True):
        if self.control(db).get('paused', True):
            raise ValueError('applications_paused')
        active = self.getmeta(db, 'active')
        if not self.owner or not active or (active['run'], active['slug'], active['owner']) != (self.pilot, item['slug'], self.owner):
            raise ValueError('active_owner_required')
        if data.get('active') != item['slug']:
            raise ValueError('application_not_active')
        if budget and (item.get('tool_calls', 0) >= self.max_calls or
                       item.get('browser_seconds', 0) + elapsed(item.get('interval_started_at')) >= self.max_seconds):
            raise ValueError('application_budget_exhausted_block_and_move_on')

    def finish_interval(self, item):
        item['browser_seconds'] = item.get('browser_seconds', 0) + elapsed(item.pop('interval_started_at', None))
        item['last_stopped_at'] = now()

    def change(self, slug, event, payload):
        result = {}
        with self.transaction() as (db, data):
            item = next((x for x in data.get('applications', []) if x['slug'] == slug), None)
            if item is None:
                raise ValueError('unknown_application')
            if event in ('select', 'resume'):
                if self.control(db).get('paused', True):
                    raise ValueError('applications_paused')
                if not self.owner:
                    raise ValueError('owner_identity_required')
                if data.get('active'):
                    raise ValueError('finish_active_application_first')
                if self.getmeta(db, 'active') or any(d.get('active') for _, d in self.all_runs(db)):
                    raise ValueError('another_run_active_reconcile_owner')
                if item['state'] != ('blocked' if event == 'resume' else 'pending') or item.get('attempt_id'):
                    raise ValueError('application_already_processed_reconcile_instead')
                self.duplicate(db, item)
                if item.get('tool_calls', 0) >= self.max_calls or item.get('browser_seconds', 0) >= self.max_seconds:
                    raise ValueError('application_budget_exhausted')
                if self.saved_only and event == 'resume' and not payload.get('resolution'):
                    raise ValueError('saved_only_blocker_resolution_required')
                if item.get('needs_user') and not payload.get('resolution'):
                    raise ValueError('handoff_resolution_required')
                retire_blocker(item)
                item.setdefault('started_at', now())
                item['interval_started_at'] = now()
                data['active'], item['state'], data['status'] = slug, 'filling', 'running'
                self.setmeta(db, 'active', dict(run=self.pilot, slug=slug, owner=self.owner, since=now()))
            elif event == 'reconcile':
                # No browser mutations or new click permission. Reconcile a crashed
                # owner explicitly; attempted work remains uncertain permanently.
                if not payload.get('reason') or not payload.get('evidence'):
                    raise ValueError('reconciliation_evidence_required')
                if item['state'] not in ('filling', 'ready', 'submission_attempted', 'submission_outcome_uncertain'):
                    raise ValueError('nothing_to_reconcile')
                active = self.getmeta(db, 'active')
                if active and (active['run'], active['slug']) != (self.pilot, slug):
                    raise ValueError('another_run_active')
                item.update(state='submission_outcome_uncertain' if item.get('attempt_id') else 'blocked',
                            block_kind='interrupted', blocker=payload['reason'], evidence=self.evidence(payload['evidence']))
                self.finish_interval(item); data['active'] = None
                self.setmeta(db, 'active', None)
            elif event == 'reject':
                if self.saved_only:
                    raise ValueError('saved_only_no_retry_block_and_move_on')
                # Only a positive portal validation response can retire an attempt.
                # A timeout, CAPTCHA, exception or interrupted click stays uncertain.
                self.guard(db, data, item, budget=False)
                if item['state'] != 'submission_attempted' or payload.get('attempt_id') != item.get('attempt_id') or not item.get('click_consumed_at'):
                    raise ValueError('matching_consumed_attempt_required')
                if item.get('validation_recoveries', 0) >= 1:
                    raise ValueError('validation_recovery_budget_exhausted')
                evidence = self.evidence(payload['evidence'])
                observed = json.loads(Path(evidence['path']).read_text())
                try:
                    observed_at = datetime.fromisoformat(observed.get('observed_at', '').replace('Z', '+00:00'))
                    consumed_at = datetime.fromisoformat(item['click_consumed_at'])
                    timestamp_valid = (observed_at.tzinfo is not None and
                                       consumed_at <= observed_at <= datetime.now(timezone.utc))
                except (ValueError, TypeError, AttributeError):
                    timestamp_valid = False
                if (observed.get('outcome') != 'validation_rejected' or
                    observed.get('attempt_id') != item['attempt_id'] or
                    observed.get('confirmation_present') is not False or
                    observed.get('form_present') is not True or
                    not isinstance(observed.get('errors'), list) or not observed['errors'] or
                    not all(isinstance(e, str) and e.strip() for e in observed['errors']) or
                    urlparse(observed.get('url', '')).hostname != urlparse(item['url']).hostname or
                    urlparse(observed.get('url', '')).path != urlparse(item['review']['url']).path or
                    not timestamp_valid):
                    raise ValueError('explicit_portal_validation_evidence_required')
                item.setdefault('rejected_attempts', []).append(dict(
                    attempt_id=item['attempt_id'], attempted_at=item['attempted_at'],
                    click_consumed_at=item['click_consumed_at'], evidence=evidence, at=now()))
                db.execute('DELETE FROM attempts WHERE run=? AND slug=? AND attempt_id=?',
                           (self.pilot, slug, item['attempt_id']))
                for key in ('attempt_id', 'attempted_at', 'click_consumed_at', 'review'):
                    item.pop(key, None)
                item['validation_recoveries'] = item.get('validation_recoveries', 0) + 1
                item['state'] = 'filling'  # a new full review is mandatory
            elif event == 'confirm':
                # Recording a receipt is permitted while paused and after a crash.
                if item['state'] not in ('submission_attempted', 'submission_outcome_uncertain') or payload.get('attempt_id') != item.get('attempt_id'):
                    raise ValueError('matching_attempt_required')
                if not payload.get('confirmation') or not payload.get('url'):
                    raise ValueError('observed_confirmation_required')
                if not same_destination(item['url'], payload['url'], confirmation=True):
                    raise ValueError('confirmation_destination_mismatch')
                receipt = self.evidence(payload['evidence'])
                retire_blocker(item)
                item.update(state='submission_confirmed', confirmation=payload['confirmation'],
                            confirmation_url=payload['url'], receipt=receipt, confirmed_at=now())
                self.finish_interval(item)
                active = self.getmeta(db, 'active')
                if active and (active['run'], active['slug']) == (self.pilot, slug):
                    self.setmeta(db, 'active', None)
                if data.get('active') == slug:
                    data['active'] = None
            else:
                if event == 'block':
                    # Stopping is always possible, even after a pause or budget hit.
                    if data.get('active') != slug:
                        raise ValueError('application_not_active')
                    active = self.getmeta(db, 'active')
                    if not self.owner or not active or active['owner'] != self.owner:
                        raise ValueError('active_owner_required')
                elif event == 'gate' and self.saved_only:
                    # A hard limit releases the row in the same transaction;
                    # it must not leave the queue waiting for another recovery.
                    self.guard(db, data, item, budget=False)
                else:
                    self.guard(db, data, item)
                if event == 'gate':
                    if item['state'] not in ('filling', 'ready'):
                        raise ValueError('submission_already_attempted_reconcile')
                    calls = payload.get('tool_calls', 1)
                    if type(calls) is not int or not 1 <= calls <= self.max_calls:
                        raise ValueError('invalid_bounded_tool_call_count')
                    exhausted = (item.get('tool_calls', 0) + calls > self.max_calls or
                                 item.get('browser_seconds', 0) + elapsed(item.get('interval_started_at')) >= self.max_seconds)
                    if exhausted and not self.saved_only:
                        raise ValueError('application_budget_exhausted')
                    if exhausted:
                        item.update(state='blocked', block_kind='budget', needs_user=False,
                                    blocker='Saved-only execution limit reached; move to the next pending row.')
                        self.finish_interval(item); data['active'] = None
                        self.setmeta(db, 'active', None)
                        result = dict(allowed=False, disposition='skip', reason='application_budget_exhausted')
                    else:
                        item['tool_calls'] = item.get('tool_calls', 0) + calls
                        result = dict(allowed=True, run=self.pilot, slug=slug, owner=self.owner, at=now(),
                                      execution_strategy='saved-only' if self.saved_only else 'legacy-assisted',
                                      state=item['state'], tool_calls=item['tool_calls'])
                elif event == 'review':
                    if item['state'] != 'filling' or not all(payload.get(k) is True for k in
                            ('required_complete', 'upload_verified', 'source_verified', 'values_verified')):
                        raise ValueError('complete_review_and_verified_values_upload_source_required')
                    if any(payload.get(k) != item[k] for k in ('company', 'requisition')):
                        raise ValueError('application_identity_mismatch')
                    if not same_destination(item['url'], payload['url']):
                        raise ValueError('review_destination_mismatch')
                    documents = payload.get('documents', {})
                    if not all(documents.get(k) for k in ('resume', 'cover_letter')):
                        raise ValueError('both_documents_required')
                    packet_ref, packet = verify(self.root, item, payload['packet'], documents)
                    answer_snapshot = self.evidence(payload['answer_snapshot'])
                    ProfileAnswers.validate_snapshot(answer_snapshot['path'])
                    observed = payload.get('observed_filenames', [])
                    if Path(documents['resume']).name == Path(documents['cover_letter']).name:
                        raise ValueError('distinct_attachment_filenames_required')
                    if Path(documents['resume']).name not in observed:
                        raise ValueError('uploaded_resume_filename_mismatch')
                    if payload.get('cover_letter_field') == 'present':
                        if Path(documents['cover_letter']).name not in observed:
                            raise ValueError('cover_letter_upload_required')
                    elif payload.get('cover_letter_field') == 'absent':
                        self.evidence(payload['cover_letter_absence_evidence'])
                    else:
                        raise ValueError('cover_letter_field_presence_required')
                    expected = {Path(documents['resume']).name}
                    if payload['cover_letter_field'] == 'present':
                        expected.add(Path(documents['cover_letter']).name)
                    if set(observed) != expected:
                        raise ValueError('unexpected_or_unreplaced_attachment')
                    item['review'] = dict(payload, evidence=self.evidence(payload['evidence']),
                                          documents=packet['documents'], packet=packet_ref, answer_snapshot=answer_snapshot)
                    if payload.get('cover_letter_field') == 'absent':
                        item['review']['cover_letter_absence_evidence'] = self.evidence(payload['cover_letter_absence_evidence'])
                    item['state'] = 'ready'
                elif event == 'attempt':
                    if item['state'] != 'ready' or item.get('attempt_id'):
                        raise ValueError('duplicate_or_unreviewed_submission')
                    if not data.get('authorization'):
                        raise ValueError('explicit_submission_authorization_required')
                    self.duplicate(db, item)
                    review = item['review']
                    for record in [review['evidence'], review['packet'], review['answer_snapshot'], *review['documents'].values()]:
                        unchanged(record)
                    ProfileAnswers.validate_snapshot(review['answer_snapshot']['path'])
                    if review.get('cover_letter_absence_evidence'):
                        unchanged(review['cover_letter_absence_evidence'])
                    verify(self.root, item, review['packet']['path'], {k: v['path'] for k, v in review['documents'].items()})
                    item.update(state='submission_attempted', attempt_id=str(uuid.uuid4()), attempted_at=now())
                    for key in identities(item):
                        db.execute('INSERT INTO attempts VALUES (?,?,?,?)', (key, self.pilot, slug, item['attempt_id']))
                    result.update(may_click_submit=True, attempt_id=item['attempt_id'], click_budget=1,
                                  run=self.pilot, slug=slug, owner=self.owner, at=now())
                elif event == 'consume':
                    if item['state'] != 'submission_attempted' or item.get('attempt_id') != payload.get('attempt_id') or item.get('click_consumed_at'):
                        raise ValueError('attempt_click_already_consumed_or_mismatched')
                    item['click_consumed_at'] = now()
                    result = dict(allowed=True, run=self.pilot, slug=slug, owner=self.owner,
                                  attempt_id=item['attempt_id'], at=now(), click_budget=1)
                elif event == 'block':
                    if not payload.get('reason') or payload.get('kind') not in KINDS:
                        raise ValueError('specific_blocker_kind_and_reason_required')
                    item.update(state='submission_outcome_uncertain' if item.get('attempt_id') else 'blocked',
                                block_kind=payload['kind'], blocker=payload['reason'],
                                evidence=self.evidence(payload['evidence']), needs_user=bool(payload.get('needs_user')))
                    if item['needs_user']:
                        item['user_handoffs'] = item.get('user_handoffs', 0) + 1
                    self.finish_interval(item); data['active'] = None
                    self.setmeta(db, 'active', None)
                elif event == 'recover':
                    if self.saved_only:
                        raise ValueError('saved_only_no_retry_block_and_move_on')
                    if item['state'] not in ('filling', 'ready') or item.get('recoveries', 0) >= 1:
                        raise ValueError('recovery_budget_exhausted_or_submission_already_attempted')
                    item['recoveries'] = item.get('recoveries', 0) + 1
                    item['recovery'] = dict(reason=payload['reason'], evidence=self.evidence(payload['evidence']))
                else:
                    raise ValueError('unknown_event')
            data.setdefault('history', []).append(dict(at=now(), slug=slug, event=event, state=item['state']))
            if all(x['state'] in TERMINAL for x in data['applications']):
                data['status'] = 'completed'
        return result or {'slug': slug, 'state': item['state']}

    def route_page(self, payload):
        """Resolve local facts and park a missing-answer row in one CLI call."""
        slug = payload['slug']
        state = self.status()
        item = next(x for x in state['applications'] if x['slug'] == slug)
        with self.db() as db:
            self.guard(db, state, item, budget=False)
        resolver = ProfileAnswers(self.root, payload.get('snapshot'), application=item)
        result = resolver.resolve_page(payload['page'], slug, item['company'], payload.get('context'),
                                       payload.get('affiliates', []), payload.get('source'))
        if result['disposition'] == 'skip':
            reasons = list(dict.fromkeys(x['label'] + ': ' + x['reason'] for x in result['unresolved']))
            self.change(slug, 'block', dict(kind='unknown_question', reason='; '.join(reasons),
                                          evidence=payload['evidence'], needs_user=True))
            result['answers'] = []
            result['parked'] = True
        return result

    def needs(self):
        groups = defaultdict(list)
        with self.db() as db:
            for run, data in self.all_runs(db):
                for item in data.get('applications', []):
                    if item.get('needs_user') and item['state'] != 'submission_confirmed':
                        kind = item.get('block_kind', 'unknown_question')
                        groups[kind].append(dict(run=run, slug=item['slug'], reason=item.get('blocker'),
                                                immediate=kind in ('email_code', 'captcha'),
                                                url=item.get('url')))
        return dict(groups)

    def report(self):
        data = self.status(); rows = []
        families = defaultdict(list)
        for item in data['applications']:
            duration = item.get('browser_seconds', 0) + elapsed(item.get('interval_started_at'))
            total = elapsed(item.get('started_at'), item.get('confirmed_at'))
            row = {k: item.get(k) for k in ('slug', 'state', 'ats', 'recoveries', 'user_handoffs', 'tool_calls')}
            row.update(browser_seconds=round(duration, 2), preparation_seconds=item.get('preparation_seconds', 0),
                       elapsed_seconds=round(total, 2), waiting_seconds=round(max(0, total-duration), 2),
                       attempted=bool(item.get('attempt_id')), metrics_available='browser_seconds' in item and 'started_at' in item)
            rows.append(row)
            if row['metrics_available'] and item['state'] == 'submission_confirmed':
                families[item.get('ats', 'unknown')].append(duration)
        confirmed = data['counts'].get('submission_confirmed', 0)
        return dict(run=self.pilot, paused=data['paused'], counts=data['counts'], applications=rows,
                    median_browser_seconds={k: round(median(v), 2) for k, v in families.items()},
                    acceptance={'minimum_confirmed': 8, 'required_total': 10,
                                'volume_met': len(rows) == 10 and confirmed >= 8 and all(x['state'] in TERMINAL for x in rows),
                                'note': 'Live acceptance additionally requires zero identity, duplicate, saved-answer or attachment defects; synthetic passes cannot prove this.'})

    def sync(self):
        # The ledger commits first; these projections are idempotently repairable.
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            data = json.loads(db.execute('SELECT payload FROM runs WHERE id=?', (self.pilot,)).fetchone()[0])
            confirmed = [x for x in data['applications'] if x['state'] == 'submission_confirmed']
            for item in confirmed:
                try:
                    unchanged(item['receipt'])
                except ExecutionError:
                    raise ValueError('confirmation_evidence_changed') from None
            paths = {self.root / p for p in ('.yapply/tracker.json', 'applications/tracker.json')}
            for item in confirmed:
                if item.get('source_queue'):
                    path = (self.root / item['source_queue']['path']).resolve()
                    if self.root not in path.parents:
                        raise ValueError('workspace_source_queue_required')
                    paths.add(path)
            for path in paths:
                if not path.exists():
                    continue
                tracker = json.loads(path.read_text()); rows = tracker.get('applications', tracker.get('items'))
                if rows is None:
                    raise ValueError('unsupported_tracker_shape')
                for item in confirmed:
                    source = item.get('source_queue', {})
                    is_queue = 'items' in tracker
                    if is_queue and str(path) != str((self.root / source.get('path', '')).resolve()):
                        continue
                    if isinstance(rows, dict):
                        row = rows.setdefault(item['slug'], {})
                    else:
                        key, value = ('id', source.get('id')) if is_queue else ('slug', item['slug'])
                        row = next((x for x in rows if x.get(key) == value), None)
                        if row is None:
                            if is_queue:
                                raise ValueError('source_queue_row_missing')
                            row = {'slug': item['slug']}; rows.append(row)
                    retire_blocker(row)
                    progressed = row.get('status') in ('interviewing', 'interview', 'offer', 'rejected', 'withdrawn')
                    projected_status = 'submission_confirmed' if is_queue else (row['status'] if progressed else 'applied')
                    row.update(status=projected_status,
                               company=item['company'], role=item['role'], requisition=item['requisition'],
                               applied_on=item['confirmed_at'][:10], updated_at=item['confirmed_at'],
                               submission_receipt=str(self.path))
                    if not is_queue:
                        row['url'] = item['url']
                atomic_json(path, tracker)
            atomic_json(self.path, data)
            atomic_json(self.execution / 'active.json', self.getmeta(db, 'active'))
            db.commit()
        return {'confirmed_synced': len(confirmed)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--pilot', default='workspace')
    parser.add_argument('--owner', help='Stable host session/thread ID; never a PID or expiring lease')
    parser.add_argument('command', choices=['init', 'status', 'resolve', 'resolve-page', 'route-page', 'compile', 'save-answer', 'seal', 'reuse', 'pause', 'enable',
        'select', 'resume', 'gate', 'review', 'attempt', 'consume', 'confirm', 'reject', 'block', 'recover', 'reconcile', 'sync', 'needs', 'report'])
    parser.add_argument('--slug'); parser.add_argument('--file', type=Path)
    args = parser.parse_args()
    try:
        supervisor = Supervisor(args.root, args.pilot, args.owner)
        payload = json.loads(args.file.read_text()) if args.file else {}
        if args.command == 'init': result = supervisor.init(payload)
        elif args.command in ('status', 'sync', 'needs', 'report'): result = getattr(supervisor, args.command)()
        elif args.command == 'pause': result = supervisor.pause(payload.get('reason'))
        elif args.command == 'enable': result = supervisor.enable(payload)
        elif args.command == 'compile': result = ProfileAnswers(args.root).compile()
        elif args.command == 'save-answer': result = ProfileAnswers(args.root).save_answer(payload)
        elif args.command == 'route-page': result = supervisor.route_page(payload)
        elif args.command == 'reuse':
            result = reuse(args.root, payload['application'], payload['destination'],
                           payload.get('catalog', 'output/role-library/catalog.json'))
        elif args.command == 'resolve':
            resolver = ProfileAnswers(args.root, payload.get('snapshot'), application=payload.get('application'))
            result = resolver.resolve(payload['question'], payload['slug'], payload['company'], payload.get('affiliates', []))
            result = result or {'status': 'unknown_question', 'question': payload['question']['label']}
        elif args.command == 'resolve-page':
            resolver = ProfileAnswers(args.root, payload.get('snapshot'), application=payload.get('application'))
            result = resolver.resolve_page(payload['page'], payload['slug'], payload['company'], payload.get('context'),
                                           payload.get('affiliates', []), payload.get('source'))
        elif args.command == 'seal': result = seal(args.root, payload['application'], payload['review'], payload['destination'])
        else: result = supervisor.change(args.slug, args.command, payload)
        print(json.dumps(result, indent=2))
    except (ValueError, KeyError, OSError, sqlite3.Error) as exc:
        print(json.dumps({'error': str(exc)})); return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
