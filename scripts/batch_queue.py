#!/usr/bin/env python3
"""Private, resumable queue for one supervising Dots task. Never submits."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

import application_worker as worker
import dots_adapter
import execution_workflow


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class BatchQueue:
    def __init__(self, root, batch):
        if not worker.yapply.SLUG_PATTERN.fullmatch(batch):
            raise worker.WorkerError("Invalid batch name")
        self.root, self.batch = root.resolve(), batch
        self.adapter = dots_adapter.DotsAdapter(self.root)
        self.store = self.adapter.store
        self.db = self.store.db
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS batches (
                name TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, pilot_limit INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS batch_items (
                batch TEXT NOT NULL, slug TEXT NOT NULL, rank INTEGER NOT NULL,
                spec TEXT NOT NULL, state TEXT NOT NULL, report TEXT NOT NULL,
                plan_hash TEXT, run_id TEXT, attempted INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(batch, slug));
        """)
        if 'screened' not in {r[1] for r in self.db.execute('PRAGMA table_info(batch_items)')}:
            with self.db:
                self.db.execute('ALTER TABLE batch_items ADD COLUMN screened INTEGER NOT NULL DEFAULT 0')
                self.db.execute("UPDATE batch_items SET screened=1 WHERE state!='needs_mapping' OR attempted=1")
        self.workflow = execution_workflow.Workflow(self)

    def close(self):
        self.adapter.close()

    @contextmanager
    def lock(self):
        import fcntl
        with (self.store.base / "batch.lock").open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise worker.WorkerError("Another batch coordinator is active") from exc
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def local_file(self, value):
        p = (self.root / value).resolve()
        if self.root not in p.parents or not p.is_file():
            raise worker.WorkerError("Batch evidence and documents must be files inside the workspace")
        return p

    def rows(self):
        if not self.db.execute("SELECT 1 FROM batches WHERE name=?", (self.batch,)).fetchone():
            raise worker.WorkerError("Unknown batch; import a manifest first")
        self.db.row_factory = sqlite3.Row
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM batch_items WHERE batch=? ORDER BY rank", (self.batch,))]

    def item(self, slug):
        for row in self.rows():
            if row['slug'] == slug:
                return row
        raise worker.WorkerError("Application is not in this batch")

    def save(self, slug, state, report):
        with self.db:
            self.db.execute("UPDATE batch_items SET state=?,report=?,screened=MAX(screened,?) WHERE batch=? AND slug=?",
                            (state, json.dumps(report), int(state != 'needs_mapping'), self.batch, slug))

    def guard(self, spec):
        """Reconcile both trackers immediately before choosing or running a job."""
        for relative, allowed in ((".yapply/tracker.json", {"ready"}),
                                  ("applications/tracker.json", {"prepared", "ready"})):
            path = self.root / relative
            if not path.exists():
                if relative.startswith('.yapply'):
                    return 'missing_primary_tracker'
                continue
            rows = worker.yapply.read_json(path)['applications']
            row = rows.get(spec['slug']) if isinstance(rows, dict) else next(
                (r for r in rows if r['slug'] == spec['slug']), None)
            if not row or row.get('status') not in allowed or row.get('applied_on'):
                return 'tracker_requires_reconciliation:' + relative
        for f in spec['documents'].values():
            p = self.local_file(f['path'])
            if sha(p) != f['sha256']:
                return 'document_changed'
        return None

    def import_manifest(self, manifest):
        if manifest.get('schema_version') != 1 or manifest.get('batch') != self.batch:
            raise worker.WorkerError("Manifest version or batch name mismatch")
        entries = manifest.get('entries', [])
        limit = manifest.get('pilot_limit', 3)
        if not entries or not isinstance(limit, int) or not 1 <= limit <= 5:
            raise worker.WorkerError("Manifest needs entries and a pilot limit from 1 to 5")
        seen, normalized = set(), []
        for raw in entries:
            spec = dict(raw)
            slug = spec.get('slug', '')
            if not worker.yapply.SLUG_PATTERN.fullmatch(slug) or slug in seen:
                raise worker.WorkerError("Invalid or duplicate application slug")
            seen.add(slug)
            worker.check_url(spec['url'])
            if not spec.get('documents', {}).get('resume'):
                raise worker.WorkerError("Each application needs its prepared resume")
            spec['documents'] = {k: {'path': str(self.local_file(v)), 'sha256': sha(self.local_file(v))}
                                 for k, v in spec['documents'].items()}
            normalized.append(spec)
        fingerprint = worker.digest({'entries': normalized, 'pilot_limit': limit})
        existing = self.db.execute("SELECT fingerprint FROM batches WHERE name=?", (self.batch,)).fetchone()
        if existing:
            if existing[0] != fingerprint:
                raise worker.WorkerError("Batch changed; create a new batch name instead of resetting progress")
            return self.status()
        with self.db:
            self.db.execute("INSERT INTO batches VALUES (?,?,?)", (self.batch, fingerprint, limit))
            for rank, spec in enumerate(normalized):
                problem = self.guard(spec)
                self.db.execute("INSERT INTO batch_items(batch,slug,rank,spec,state,report,screened) VALUES(?,?,?,?,?,?,?)",
                    (self.batch, spec['slug'], rank, json.dumps(spec),
                     'excluded' if problem else 'needs_mapping', json.dumps({'reason': problem} if problem else {}), int(bool(problem))))
        return self.status()

    def status(self):
        rows = self.rows()
        return {'batch': self.batch, 'total': len(rows),
                'states': dict(Counter(r['state'] for r in rows)),
                'attempted': sum(r['attempted'] for r in rows),
                'screened': sum(r['screened'] for r in rows),
                'focus': self.workflow.focus(),
                'pilot_limit': self.db.execute('SELECT pilot_limit FROM batches WHERE name=?', (self.batch,)).fetchone()[0],
                'submits': False,
                'items': [{'slug': r['slug'], 'state': r['state'], 'run_id': r['run_id'],
                           'report': json.loads(r['report'])} for r in rows]}

    def reconcile(self):
        for row in self.rows():
            if row['state'] != 'running':
                continue
            if not row['run_id']:
                self.save(row['slug'], 'interrupted', {'reason': 'launch_receipt_missing_inspect_before_retry'})
                continue
            report = self.adapter.status(row['run_id'])
            self.save(row['slug'], report['state'], report)

    def next_item(self):
        self.reconcile()
        summary = self.status()
        if summary['states'].get('running') or summary['states'].get('unknown'):
            return {'state': 'waiting_for_worker', 'batch': self.batch}
        focus = self.workflow.focus()
        if focus:
            if getattr(self, 'command_scope', None) is not None and focus['slug'] not in self.command_scope:
                return {'state': 'waiting_for_manual_application', 'focus': focus,
                        'next_action': 'Checkpoint and release the previous focus before switching command scope.'}
            if focus['batch'] == self.batch and self.item(focus['slug'])['state'] in (
                    'submission_attempted', 'submission_outcome_uncertain'):
                return {'state': 'submission_outcome_uncertain', 'slug': focus['slug'],
                        'next_action': 'Inspect the employer portal before any retry',
                        'receipt': self.workflow.submission(focus['slug'])}
            if focus['batch'] != self.batch:
                return {'state': 'waiting_for_manual_application', 'focus': focus}
            if self.item(focus['slug'])['state'] != 'plan_ready':
                return self.workflow.resume(focus['slug'])
        if summary['states'].get('manual_in_progress'):
            return {'state': 'waiting_for_manual_application', 'batch': self.batch,
                    'next_action': 'Another coordinator is working on a selected form; do not open more applications.'}
        # An explicitly scoped command should resolve its previously inspected roles,
        # rather than re-entering the exhausted global screening loop.
        scope = getattr(self, 'command_scope', None)
        if scope is not None and not focus:
            for slug in scope:
                row = self.item(slug)
                if row['state'] not in ('needs_input', 'unsupported', 'blocked', 'workflow_paused'):
                    continue
                checkpoint = self.workflow.checkpoint(slug)
                if checkpoint and checkpoint['status'] == 'ready_for_review':
                    continue
                if checkpoint:
                    return self.workflow.resume(slug, claim=True)
                spec = json.loads(row['spec'])
                problem = self.guard(spec)
                if problem:
                    return {'state': 'blocked', 'slug': slug, 'reason': problem}
                return {'state': 'inspect_application', 'application': spec,
                        'previous_report': json.loads(row['report']),
                        'next_action': 'Inspect this selected role and save an identity checkpoint before entering data.'}
        # A pilot counts distinct attempted applications, including blocked ones.
        # Mapped forms take priority over opening more postings. Screening is also
        # bounded: parked roles must not allow an endless zero-fill pilot.
        for row in sorted(self.rows(), key=lambda r: r['state'] != 'plan_ready'):
            scope = getattr(self, 'command_scope', None)
            if scope is not None and row['slug'] not in scope:
                continue
            if focus and row['slug'] != focus['slug']:
                continue
            if row['state'] not in ('needs_mapping', 'plan_ready'):
                continue
            if row['state'] == 'needs_mapping' and not row['screened'] and summary['screened'] >= summary['pilot_limit']:
                continue
            if not row['attempted'] and summary['attempted'] >= summary['pilot_limit']:
                continue
            spec = json.loads(row['spec'])
            try:
                problem = self.guard(spec)
            except (OSError, ValueError):
                problem = 'document_or_tracker_unreadable'
            if problem:
                self.save(row['slug'], 'excluded', {'reason': problem})
                summary = self.status()
                continue
            account = self.store.base / 'account.json'
            account_data = worker.yapply.read_json(account) if account.exists() else {}
            return {'state': row['state'], 'application': spec,
                    'account': {k: account_data[k] for k in ('email', 'source') if k in account_data},
                    'profile': str(self.root / '.yapply/profile.json'),
                    'plan_directory': str(self.store.base / 'plans'), 'submits': False}
        state = ('pilot_limit_reached' if summary['attempted'] >= summary['pilot_limit'] else
                 'needs_resolution' if summary['screened'] >= summary['pilot_limit'] else 'no_actionable_items')
        return {'state': state, 'batch': self.batch,
                'next_action': 'Resolve an already inspected application; do not keep screening new roles.',
                'blockers': [{'slug': r['slug'], 'state': r['state'], 'report': json.loads(r['report'])}
                             for r in self.rows() if r['state'] in ('needs_input', 'unsupported', 'blocked', 'workflow_paused')]}

    def attach_plan(self, slug, path, replace=False):
        row = self.item(slug)
        spec = json.loads(row['spec'])
        if row['state'] in ('running', 'unknown', 'excluded', 'closed', 'submission_attempted',
                            'submission_outcome_uncertain', 'submission_confirmed'):
            raise worker.WorkerError("Resolve current application state before attaching a plan")
        problem = self.guard(spec)
        if problem:
            raise worker.WorkerError(problem)
        raw, answer_refs = self.workflow.resolve_plan(slug, worker.yapply.read_json(path))
        plan = worker.validate_plan(raw, path.parent)
        checkpoint = self.workflow.checkpoint(slug)
        if self.store.command_id and not checkpoint:
            raise worker.WorkerError('Bound execution requires a live identity checkpoint before mapping fields')
        if checkpoint and any(p['kind'] == 'local_state' for p in self.workflow.resume(slug)['blockers']):
            raise worker.WorkerError('Checkpoint evidence or destination changed; inspect and record a fresh checkpoint')
        expected_url = checkpoint['url'] if checkpoint else spec['url']
        if plan['slug'] != slug or worker.destination(plan['url']) != worker.destination(expected_url):
            raise worker.WorkerError("Plan must match the selected application and destination")
        permitted = {v['path']: v['sha256'] for v in spec['documents'].values()}
        attachments = [f for f in plan['fields'] if f['kind'] == 'file']
        if not checkpoint and not any(f['path'] == spec['documents']['resume']['path'] for f in attachments):
            raise worker.WorkerError("Plan must attach this application's prepared resume")
        if any(permitted.get(f['path']) != f['sha256'] for f in attachments):
            raise worker.WorkerError("Attachment does not match this application's pinned documents")
        if any('synthetic' in f['source'].lower() for f in plan['fields']):
            raise worker.WorkerError("Synthetic answers cannot be used in a real application batch")
        fingerprint = worker.digest(plan)
        if row['plan_hash'] == fingerprint and not replace:
            return {'slug': slug, 'state': row['state'], 'unchanged': True}
        if row['plan_hash'] and not replace:
            raise worker.WorkerError("Plan changed; review and use --replace")
        with self.store.lock():
            self.store.enqueue(plan, replace=replace)
            with self.db:
                self.db.execute('UPDATE batch_items SET plan_hash=?,run_id=NULL WHERE batch=? AND slug=?',
                                (fingerprint, self.batch, slug))
                self.workflow.pin_answers(slug, answer_refs)
            self.save(slug, 'plan_ready', {})
        return {'slug': slug, 'state': 'plan_ready'}

    def run(self, limit=3, headed=False):
        if not 1 <= limit <= 5:
            raise worker.WorkerError("Run limit must be 1 to 5")
        completed = []
        for _ in range(limit):
            item = self.next_item()
            if item['state'] != 'plan_ready':
                break
            slug = item['application']['slug']
            row = self.item(slug)
            if self.workflow.checkpoint(slug) and any(
                    p['kind'] == 'local_state' for p in self.workflow.resume(slug)['blockers']):
                self.save(slug, 'blocked', {'reason': 'checkpoint_changed_reinspect'})
                continue
            if self.workflow.answers_changed(slug):
                self.save(slug, 'blocked', {'reason': 'saved_answer_changed_rebuild_plan'})
                continue
            if worker.digest(self.store.plan(slug)) != row['plan_hash']:
                self.save(slug, 'blocked', {'reason': 'worker_plan_changed_reinspect'})
                continue
            with self.db:
                self.db.execute('UPDATE batch_items SET attempted=1,run_id=NULL,state=? WHERE batch=? AND slug=?',
                                ('running', self.batch, slug))
            try:
                receipt = self.adapter.start(slug, headed=headed, review_seconds=0,
                    command_id=self.store.command_id, worker_thread=self.store.worker_thread)
                if receipt.get('slug') != slug:
                    raise worker.WorkerError('Worker receipt belongs to another application')
                with self.db:
                    self.db.execute('UPDATE batch_items SET run_id=? WHERE batch=? AND slug=?',
                                    (receipt['run_id'], self.batch, slug))
                result = self.adapter.wait(receipt['run_id'], 15)
                self.save(slug, result['state'], result)
                completed.append(result)
                if result['state'] in ('running', 'unknown', 'interrupted'):
                    break
                if result.get('error') in ('TargetClosedError', 'worker_timeout'):
                    break  # Host failure: don't burn through the rest of the queue.
            except Exception as exc:
                self.save(slug, 'interrupted', {'reason': type(exc).__name__, 'next_action': 'inspect_before_retry'})
                break
        return {'batch': self.batch, 'results': completed, 'summary': self.status()}

    def park(self, slug, state, reason, evidence):
        row = self.item(slug)
        if row['state'] in ('running', 'unknown', 'ready_for_review', 'submission_attempted',
                            'submission_outcome_uncertain', 'submission_confirmed'):
            raise worker.WorkerError("Inspect active/completed work before changing it")
        if state not in ('closed', 'needs_input', 'unsupported') or not reason.strip():
            raise worker.WorkerError('Use closed, needs_input or unsupported with a reason')
        path = self.local_file(str(evidence))
        self.save(slug, state, {'reason': reason, 'evidence': str(path), 'evidence_sha256': sha(path)})
        return {'slug': slug, 'state': state}

    def set_destination(self, slug, url, evidence):
        row = self.item(slug)
        if row['state'] in ('running', 'unknown', 'ready_for_review', 'excluded', 'closed',
                            'submission_attempted', 'submission_outcome_uncertain', 'submission_confirmed'):
            raise worker.WorkerError('Resolve current application state before changing its destination')
        worker.check_url(url)
        path = self.local_file(str(evidence))
        spec = json.loads(row['spec'])
        spec.setdefault('original_url', spec['url'])
        spec['url'] = url
        report = {'reason': 'destination_reviewed', 'evidence': str(path), 'evidence_sha256': sha(path)}
        with self.db:
            self.db.execute('UPDATE batch_items SET spec=?,state=?,report=?,plan_hash=NULL,run_id=NULL,screened=1 WHERE batch=? AND slug=?',
                (json.dumps(spec), 'needs_mapping', json.dumps(report), self.batch, slug))
        return {'slug': slug, 'state': 'needs_mapping', 'next_action': 'inspect_and_replace_plan'}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, required=True)
    p.add_argument('--batch', required=True)
    p.add_argument('--command-id')
    p.add_argument('--worker-thread')
    sub = p.add_subparsers(dest='command', required=True)
    imp = sub.add_parser('import'); imp.add_argument('manifest', type=Path)
    sub.add_parser('status').add_argument('--compact', action='store_true')
    sub.add_parser('next')
    sub.add_parser('questions')
    submission = sub.add_parser('submission'); submission.add_argument('slug'); submission.add_argument('file', type=Path)
    sync = sub.add_parser('sync-submission'); sync.add_argument('slug')
    answer = sub.add_parser('answer'); answer.add_argument('file', type=Path)
    answer.add_argument('--replace', action='store_true')
    checkpoint = sub.add_parser('checkpoint'); checkpoint.add_argument('slug'); checkpoint.add_argument('file', type=Path)
    resume = sub.add_parser('resume'); resume.add_argument('slug')
    release = sub.add_parser('release'); release.add_argument('slug')
    plan = sub.add_parser('plan'); plan.add_argument('slug'); plan.add_argument('file', type=Path)
    plan.add_argument('--replace', action='store_true')
    run = sub.add_parser('run'); run.add_argument('--limit', type=int, default=3)
    run.add_argument('--headed', action='store_true')
    park = sub.add_parser('park'); park.add_argument('slug')
    park.add_argument('--state', required=True); park.add_argument('--reason', required=True)
    park.add_argument('--evidence', type=Path, required=True)
    dest = sub.add_parser('destination'); dest.add_argument('slug'); dest.add_argument('url')
    dest.add_argument('--evidence', type=Path, required=True)
    args = p.parse_args(argv)
    q = None
    try:
        q = BatchQueue(args.root, args.batch)
        q.store.command_id, q.store.worker_thread = args.command_id, args.worker_thread
        if args.command in ('status', 'questions'):
            result = q.status() if args.command == 'status' else q.workflow.questions()
            if args.command == 'status' and args.compact:
                result.pop('items', None)
        else:
            recording = args.command in ('checkpoint', 'answer', 'sync-submission')
            if args.command == 'submission':
                recording = worker.yapply.read_json(args.file).get('state') != 'submission_attempted'
            scope = q.store.gate(getattr(args, 'slug', None), record_only=recording)
            if args.command == 'submission' and scope:
                import execution_control
                execution_control.enforce(args.root, args.command_id, args.worker_thread, args.slug,
                                          submit=True, record_only=recording)
            if scope:
                q.command_scope = scope['slugs']
                import execution_control
                ctl = execution_control.Control(args.root)
                try:
                    if ctl.get(args.command_id)['batch'] != args.batch:
                        raise worker.WorkerError('Command belongs to a different batch')
                finally:
                    ctl.close()
            with q.lock():
                if args.command == 'import': result = q.import_manifest(worker.yapply.read_json(args.manifest))
                elif args.command == 'next': result = q.next_item()
                elif args.command == 'plan': result = q.attach_plan(args.slug, args.file.resolve(), args.replace)
                elif args.command == 'run': result = q.run(args.limit, args.headed)
                elif args.command == 'destination': result = q.set_destination(args.slug, args.url, args.evidence)
                elif args.command == 'answer': result = q.workflow.save_answer(worker.yapply.read_json(args.file), args.replace)
                elif args.command == 'checkpoint': result = q.workflow.save_checkpoint(args.slug, worker.yapply.read_json(args.file))
                elif args.command == 'resume': result = q.workflow.resume(args.slug, claim=True)
                elif args.command == 'release': result = q.workflow.release(args.slug)
                elif args.command == 'submission': result = q.workflow.record_submission(args.slug, worker.yapply.read_json(args.file))
                elif args.command == 'sync-submission': result = q.workflow.sync_submission(args.slug)
                else: result = q.park(args.slug, args.state, args.reason, args.evidence)
        print(json.dumps(result))
        return 0
    except (ValueError, OSError, KeyError, worker.yapply.YapplyError) as exc:
        print(json.dumps({'error': str(exc) if isinstance(exc, worker.WorkerError) else type(exc).__name__}), file=sys.stderr)
        return 2
    finally:
        if q: q.close()


if __name__ == '__main__':
    sys.exit(main())
