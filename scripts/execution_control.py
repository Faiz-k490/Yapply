#!/usr/bin/env python3
"""Durable commands for a native Codex worker chat. This module sends no messages."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import fcntl
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time
import uuid

import application_worker as worker


class Control:
    def __init__(self, root):
        self.root = root.resolve()
        self.base = worker.yapply.require_workspace(self.root) / 'execution'
        self.base.mkdir(mode=0o700, exist_ok=True)
        self.db = sqlite3.connect(self.base / 'control.sqlite3', timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS binding (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS commands (
                id TEXT PRIMARY KEY, request_key TEXT UNIQUE NOT NULL, data TEXT NOT NULL,
                state TEXT NOT NULL, heartbeat REAL, result TEXT);
            CREATE TABLE IF NOT EXISTS control_events (
                id INTEGER PRIMARY KEY, at REAL NOT NULL, command_id TEXT, event TEXT NOT NULL);
        ''')

    def close(self):
        self.db.close()

    def binding(self):
        row = self.db.execute('SELECT data FROM binding WHERE singleton=1').fetchone()
        return json.loads(row[0]) if row else None

    def event(self, command, event):
        self.db.execute('INSERT INTO control_events(at,command_id,event) VALUES (?,?,?)',
                        (time.time(), command, event))

    def bind(self, coordinator, worker_thread, host, batch):
        for value in (coordinator, worker_thread):
            try:
                uuid.UUID(value)
            except (ValueError, TypeError, AttributeError) as exc:
                raise worker.WorkerError('Use actual chat IDs returned by list_threads') from exc
        if coordinator == worker_thread or not host or not batch:
            raise worker.WorkerError('Use separate coordinator and worker chats, host and batch')
        data = dict(coordinator=coordinator, worker_thread=worker_thread, host=host,
                    batch=batch, paused=True, authorization=None)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            old = self.binding()
            if old:
                if any(old[k] != data[k] for k in ('coordinator', 'worker_thread', 'host', 'batch')):
                    raise worker.WorkerError('Already bound; preserve the existing worker and resolve ownership first')
                return old
            self.db.execute('INSERT INTO binding VALUES (1,?)', (json.dumps(data),))
            self.event(None, 'bound_paused')
        return data

    def set_paused(self, paused, source):
        if not source.strip():
            raise worker.WorkerError('Record the user instruction or reason')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            data = self.binding()
            if not data:
                raise worker.WorkerError('Bind a worker chat first')
            if not paused and self.db.execute("SELECT 1 FROM commands WHERE state='running'").fetchone():
                raise worker.WorkerError('Resolve the active command before resuming')
            data.update(paused=paused, authorization=None if paused else source)
            self.db.execute('UPDATE binding SET data=?', (json.dumps(data),))
            if paused:
                self.db.execute("UPDATE commands SET state='cancelled' WHERE state='prepared'")
            self.event(None, 'paused' if paused else 'resumed')
        return data

    def get(self, command):
        row = self.db.execute('SELECT * FROM commands WHERE id=?', (command,)).fetchone()
        if not row:
            raise worker.WorkerError('Unknown command')
        out = json.loads(row['data'])
        out.update(state=row['state'], heartbeat=row['heartbeat'],
                   result=json.loads(row['result']) if row['result'] else None)
        if out['state'] == 'running' and time.time() - (row['heartbeat'] or 0) > 300:
            out['state'] = 'outcome_uncertain'
        return out

    def abandon(self, command, reason):
        """Retire a stale local command without asserting an employer outcome.

        Hold both execution locks across the transaction. The database write lock
        serializes against a late heartbeat; old owners then fail their gate.
        No checkpoint, submission receipt, or queue status is rewritten.
        """
        if not isinstance(reason, str) or not reason.strip():
            raise worker.WorkerError('Record a concrete abandonment reason')
        with ExitStack() as stack:
            for name in ('batch.lock', 'worker.lock'):
                handle = stack.enter_context((self.base / name).open('a'))
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise worker.WorkerError('Execution lock is held; cannot abandon') from exc
            with self.db:
                self.db.execute('BEGIN IMMEDIATE')
                row = self.db.execute('SELECT state,heartbeat FROM commands WHERE id=?', (command,)).fetchone()
                if not row or row['state'] != 'running':
                    raise worker.WorkerError('Only a stored running command may be abandoned')
                if time.time() - (row['heartbeat'] or 0) <= 300:
                    raise worker.WorkerError('Heartbeat is not stale; cannot abandon')
                binding = self.binding()
                if not binding:
                    raise worker.WorkerError('Cannot preserve pause without a binding')
                binding.update(paused=True, authorization=None)
                self.db.execute('UPDATE binding SET data=?', (json.dumps(binding),))
                self.db.execute("UPDATE commands SET state='abandoned' WHERE id=?", (command,))
                self.event(command, json.dumps({'kind': 'abandoned', 'reason': reason.strip(),
                                               'employer_outcome': 'not_asserted'}))
        return self.get(command)

    def request_mcp(self, principal, batch, slug, key, authorization, mode='review'):
        """Local owner grants one scoped command to the authenticated MCP connection.

        Uses the same command slot as native chats. This is deliberately not an
        MCP tool: receiving an event cannot grant new application authority.
        """
        if not principal or not key.strip() or not authorization.strip():
            raise worker.WorkerError('MCP requests need an owner, stable key and user instruction')
        if mode not in ('review', 'submit'):
            raise worker.WorkerError('Use review or explicitly authorized submit mode')
        if not all(worker.yapply.SLUG_PATTERN.fullmatch(s) for s in (batch, slug)):
            raise worker.WorkerError('Invalid batch or application slug')
        owner = 'mcp:' + principal
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            previous = self.db.execute('SELECT id FROM commands WHERE request_key=?', ('mcp:' + key,)).fetchone()
            if previous:
                old = self.get(previous[0])
                if (old['worker_thread'], old['batch'], old['slugs'], old['authorization'], old['mode']) != (owner, batch, [slug], authorization, mode):
                    raise worker.WorkerError('Request key already belongs to a different command')
                return old
            if self.db.execute("SELECT 1 FROM commands WHERE state IN ('prepared','running')").fetchone():
                raise worker.WorkerError('Resolve the existing command; never automatically retry uncertain work')
            binding = self.binding()
            if binding and binding['paused']:
                raise worker.WorkerError('Applications are paused')
            data = dict(id=str(uuid.uuid4()), kind='execute', slugs=[slug], mode=mode,
                        batch=batch, worker_thread=owner, host='mcp', transport='mcp',
                        workspace=str(self.root), authorization=authorization,
                        created_at=time.time(), challenge=uuid.uuid4().hex)
            self.db.execute('INSERT INTO commands VALUES (?,?,?,?,?,?)',
                            (data['id'], 'mcp:' + key, json.dumps(data), 'prepared', None, None))
            self.event(data['id'], 'prepared_for_mcp')
        return self.get(data['id'])

    def paused(self):
        binding = self.binding()
        return bool(binding and binding['paused'])

    def accept_mcp(self, command, owner, execution_id):
        """One caller-chosen nonce owns the browser execution, even on redelivery."""
        try:
            uuid.UUID(execution_id)
        except (ValueError, TypeError, AttributeError) as exc:
            raise worker.WorkerError('Use a fresh UUID execution_id and retain it for retries') from exc
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            data = self.get(command)
            if data.get('transport') != 'mcp' or data['worker_thread'] != owner:
                raise worker.WorkerError('Wrong MCP owner')
            if data['state'] in ('running', 'completed'):
                if data.get('execution_id') != execution_id:
                    raise worker.WorkerError('A different MCP execution already owns this command')
                return dict(data, already_accepted=True)
            if data['state'] != 'prepared':
                raise worker.WorkerError('Command is cancelled or progress is uncertain; reconcile before continuing')
            if self.paused():
                raise worker.WorkerError('Applications are paused')
            stored = json.loads(self.db.execute('SELECT data FROM commands WHERE id=?', (command,)).fetchone()[0])
            stored['execution_id'] = execution_id
            self.db.execute("UPDATE commands SET state='running',heartbeat=?,data=? WHERE id=?",
                            (time.time(), json.dumps(stored), command))
            self.event(command, 'mcp_execution_acknowledged')
        return dict(self.get(command), already_accepted=False)

    def request(self, kind, key, slugs=(), mode='review', authorization=None):
        if kind not in ('probe', 'execute') or mode not in ('review', 'submit') or not key.strip():
            raise worker.WorkerError('Use probe/execute, review/submit, and a stable request key')
        slugs = list(slugs)
        if kind == 'probe' and (slugs or mode != 'review'):
            raise worker.WorkerError('A probe cannot authorize applications')
        if kind == 'execute' and (not 1 <= len(slugs) <= 5 or len(set(slugs)) != len(slugs)
                or any(not worker.yapply.SLUG_PATTERN.fullmatch(s) for s in slugs)):
            raise worker.WorkerError('Choose one to five explicit application slugs')
        if mode == 'submit' and (not isinstance(authorization, str) or not authorization.strip()):
            raise worker.WorkerError('Submission requires a recorded explicit user authorization')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            binding = self.binding()
            if not binding:
                raise worker.WorkerError('Bind a worker chat first')
            old = self.db.execute('SELECT id FROM commands WHERE request_key=?', (key,)).fetchone()
            if old:
                data = self.get(old[0])
                if (data['kind'], data['slugs'], data['mode'], data['authorization']) != (kind, slugs, mode, authorization):
                    raise worker.WorkerError('Request key already belongs to a different command')
                return data
            if self.db.execute("SELECT 1 FROM commands WHERE state IN ('prepared','running')").fetchone():
                raise worker.WorkerError('Resolve the existing command; never automatically retry uncertain work')
            if kind == 'execute' and binding['paused']:
                raise worker.WorkerError('Applications are paused')
            data = dict(id=str(uuid.uuid4()), kind=kind, slugs=slugs, mode=mode,
                        batch=binding['batch'], worker_thread=binding['worker_thread'], host=binding['host'],
                        workspace=str(self.root), authorization=authorization,
                        created_at=time.time(), challenge=uuid.uuid4().hex)
            self.db.execute('INSERT INTO commands VALUES (?,?,?,?,?,?)',
                            (data['id'], key, json.dumps(data), 'prepared', None, None))
            self.event(data['id'], 'prepared_not_dispatched')
        return self.get(data['id'])

    def accept(self, command, thread):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            data = self.get(command)
            if data['worker_thread'] != thread:
                raise worker.WorkerError('Command belongs to a different worker chat')
            if data['state'] == 'completed':
                return data  # Redelivery returns the same result without executing again.
            if data['state'] != 'prepared':
                raise worker.WorkerError('Command already accepted, cancelled or uncertain; inspect before retry')
            if data['kind'] == 'execute' and self.paused():
                raise worker.WorkerError('Applications are paused')
            self.db.execute("UPDATE commands SET state='running',heartbeat=? WHERE id=?", (time.time(), command))
            self.event(command, 'worker_acknowledged')
        return self.get(command)

    def gate(self, command, thread, slug=None, submit=False, heartbeat=True, record_only=False):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            data = self.get(command)
            states = ('running', 'outcome_uncertain') if record_only else ('running',)
            if data['worker_thread'] != thread or data['state'] not in states:
                raise worker.WorkerError('Worker command is not active; inspect before continuing')
            if data['kind'] != 'execute':
                raise worker.WorkerError('Probe commands cannot change applications')
            if self.paused() and not record_only:
                raise worker.WorkerError('Applications are paused; stop browser actions and report the checkpoint')
            if slug is not None and slug not in data['slugs']:
                raise worker.WorkerError('Application is outside this command scope')
            if submit and data['mode'] != 'submit':
                raise worker.WorkerError('This command stops at review')
            if heartbeat and not record_only:
                self.db.execute('UPDATE commands SET heartbeat=? WHERE id=?', (time.time(), command))
        return {'state': 'allowed', 'command_id': command, 'slugs': data['slugs'], 'mode': data['mode']}

    def finish(self, command, thread, result):
        if not isinstance(result, dict) or result.get('outcome') not in (
                'probe_passed', 'ready_for_review', 'needs_input', 'blocked', 'paused',
                'submission_confirmed', 'submission_outcome_uncertain'):
            raise worker.WorkerError('Supply a concrete result outcome')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            data = self.get(command)
            if data['worker_thread'] != thread:
                raise worker.WorkerError('Wrong worker chat')
            if data['state'] == 'completed':
                if data['result'] != result:
                    raise worker.WorkerError('Completed results are immutable')
                return data
            if data['state'] not in ('running', 'outcome_uncertain'):
                raise worker.WorkerError('Only accepted commands can return results')
            if data['kind'] == 'probe':
                expected = hashlib.sha256(data['challenge'].encode()).hexdigest()
                if result.get('outcome') != 'probe_passed' or result.get('challenge_sha256') != expected:
                    raise worker.WorkerError('Probe response does not match the challenge')
            elif result['outcome'] == 'probe_passed':
                raise worker.WorkerError('Execution needs application outcomes')
            else:
                items = result.get('applications')
                if not isinstance(items, list) or {x.get('slug') for x in items} != set(data['slugs']) or len(items) != len(data['slugs']):
                    raise worker.WorkerError('Report every requested application exactly once')
                if result['outcome'] in ('ready_for_review', 'submission_confirmed') and any(
                        item.get('outcome') != result['outcome'] for item in items):
                    raise worker.WorkerError('A success summary requires that outcome for every application')
                # Application completion is checked against durable workflow receipts, never prose.
                db = sqlite3.connect(self.base / 'worker.sqlite3')
                try:
                    for item in items:
                        outcome = item.get('outcome')
                        if outcome not in ('ready_for_review', 'needs_input', 'blocked', 'paused',
                                           'submission_confirmed', 'submission_outcome_uncertain'):
                            raise worker.WorkerError('Invalid per-application outcome')
                        if outcome == 'ready_for_review':
                            row = db.execute('SELECT data FROM application_checkpoints WHERE batch=? AND slug=?',
                                             (data['batch'], item['slug'])).fetchone()
                            if not row or json.loads(row[0])['status'] != 'ready_for_review':
                                raise worker.WorkerError('A full application review checkpoint is required')
                            checkpoint = json.loads(row[0])
                            self.verify_evidence(checkpoint)
                            spec = json.loads(db.execute('SELECT spec FROM batch_items WHERE batch=? AND slug=?',
                                              (data['batch'], item['slug'])).fetchone()[0])
                            for doc in spec['documents'].values():
                                if hashlib.sha256(Path(doc['path']).read_bytes()).hexdigest() != doc['sha256']:
                                    raise worker.WorkerError('Application documents changed after review')
                        if outcome.startswith('submission_'):
                            if data['mode'] != 'submit':
                                raise worker.WorkerError('Review commands cannot report submissions')
                            row = db.execute('SELECT data FROM submission_receipts WHERE batch=? AND slug=?',
                                             (data['batch'], item['slug'])).fetchone()
                            if not row or json.loads(row[0])['state'] != outcome:
                                raise worker.WorkerError('Submission outcome requires a matching receipt')
                            self.verify_evidence(json.loads(row[0]))
                finally:
                    db.close()
            self.db.execute("UPDATE commands SET state='completed',result=?,heartbeat=? WHERE id=?",
                            (json.dumps(result), time.time(), command))
            self.event(command, 'result_recorded')
        return self.get(command)

    def verify_evidence(self, record):
        path = Path(record['evidence']).resolve()
        if self.root not in path.parents or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != record['evidence_sha256']:
            raise worker.WorkerError('Outcome evidence is missing or changed')

    def probe(self, command, thread):
        data = self.accept(command, thread)
        if data['state'] == 'completed':
            return data
        if data['kind'] != 'probe':
            raise worker.WorkerError('Use probe only for a probe command')
        return self.finish(command, thread, dict(outcome='probe_passed',
            challenge_sha256=hashlib.sha256(data['challenge'].encode()).hexdigest(),
            workspace_access=True, application_actions=0))

    def status(self):
        rows = self.db.execute('SELECT id FROM commands ORDER BY rowid DESC LIMIT 10').fetchall()
        return dict(binding=self.binding(), commands=[self.get(r[0]) for r in rows],
                    transport='native_chat_tools', direct_dot_api=False,
                    mcp_commands_supported=True)


def enforce(root, command=None, thread=None, slug=None, submit=False, record_only=False):
    """A bound workspace must use its accepted command, including legacy CLI entrypoints."""
    path = root.resolve() / '.yapply/execution/control.sqlite3'
    if not path.exists():
        return None
    c = Control(root)
    try:
        active_mcp = c.db.execute("SELECT data FROM commands WHERE state IN ('prepared','running')").fetchall()
        if any(json.loads(row[0]).get('transport') == 'mcp' for row in active_mcp):
            raise worker.WorkerError('The MCP connection owns execution; use its tools or reconcile the command locally')
        if c.binding():
            if not command or not thread:
                raise worker.WorkerError('Bound workspace: supply --command-id and --worker-thread')
            return c.gate(command, thread, slug, submit, record_only=record_only)
    finally:
        c.close()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, required=True)
    sub = p.add_subparsers(dest='action', required=True)
    bind = sub.add_parser('bind')
    for arg in ('coordinator', 'worker-thread', 'host', 'batch'):
        bind.add_argument('--' + arg, required=True)
    for action in ('pause', 'resume'):
        sub.add_parser(action).add_argument('--source', required=True)
    request = sub.add_parser('request')
    request.add_argument('kind', choices=['probe', 'execute']); request.add_argument('--key', required=True)
    request.add_argument('--slug', action='append', default=[])
    request.add_argument('--mode', choices=['review', 'submit'], default='review')
    request.add_argument('--authorization')
    sub.add_parser('status')
    sub.add_parser('show').add_argument('command')
    abandon = sub.add_parser('abandon')
    abandon.add_argument('command')
    abandon.add_argument('--reason', required=True)
    for action in ('accept', 'gate', 'finish', 'probe'):
        a = sub.add_parser(action); a.add_argument('command'); a.add_argument('--worker-thread', required=True)
        if action == 'gate':
            a.add_argument('--slug'); a.add_argument('--submit', action='store_true')
        if action == 'finish': a.add_argument('result', type=Path)
    args = p.parse_args(argv)
    c = None
    try:
        c = Control(args.root)
        if args.action == 'bind': result = c.bind(args.coordinator, args.worker_thread, args.host, args.batch)
        elif args.action in ('pause', 'resume'): result = c.set_paused(args.action == 'pause', args.source)
        elif args.action == 'request': result = c.request(args.kind, args.key, args.slug, args.mode, args.authorization)
        elif args.action == 'status': result = c.status()
        elif args.action == 'show': result = c.get(args.command)
        elif args.action == 'abandon': result = c.abandon(args.command, args.reason)
        elif args.action == 'gate': result = c.gate(args.command, args.worker_thread, args.slug, args.submit)
        elif args.action == 'finish': result = c.finish(args.command, args.worker_thread, worker.yapply.read_json(args.result))
        else: result = getattr(c, args.action)(args.command, args.worker_thread)
        print(json.dumps(result)); return 0
    except (ValueError, OSError, sqlite3.Error, worker.yapply.YapplyError) as exc:
        print(json.dumps({'error': str(exc) if isinstance(exc, worker.WorkerError) else type(exc).__name__}), file=sys.stderr)
        return 2
    finally:
        if c: c.close()


if __name__ == '__main__':
    sys.exit(main())
