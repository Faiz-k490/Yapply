#!/usr/bin/env python3
"""Idempotent, conservative migration for the audited built-backlog workspace.

Dry-run by default. Original answers remain intact; inferred answers remain
inferred. Exact ServiceNow export wording does not become a universal answer.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
from yapply_execution.common import atomic_json, file_hash


def migrate(root, apply=False):
    root = Path(root).resolve(); base = root / '.yapply/execution'
    bank = base / 'answers'; stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup = base / 'backups' / ('answer-scope-migration-' + stamp)
    changes = []

    def write(path, value):
        if path.exists() and json.loads(path.read_text()) == value:
            return
        changes.append(str(path.relative_to(root)))
        if apply:
            if path.exists():
                dest = backup / path.relative_to(root); dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, dest)
            atomic_json(path, value)

    source_dir = bank / 'doordash-profile-reuse-20261021'
    for key in ('work_authorization.us', 'sponsorship.now', 'sponsorship.future', 'prior_internship'):
        source = source_dir / (key + '.json')
        if not source.is_file():
            continue
        raw = json.loads(source.read_text())
        constraints = {} if key == 'prior_internship' else {'jurisdiction': 'US', 'employment_context': 'internship'}
        kind = 'derived_interpretation' if key.startswith('sponsorship') else ('derived_profile_fact' if key == 'prior_internship' else 'user_confirmed_with_context')
        promoted = dict(raw, scope='global', constraints=constraints, provenance_kind=kind,
                        original_source={'file': str(source), 'sha256': file_hash(source), 'scope': raw['scope']},
                        reuse_authorization='User approved revised plan with audit corrections; preserve original meaning and provenance.')
        write(bank / 'global' / (key + '.json'), promoted)
        if key == 'sponsorship.future' and str(raw['value']).lower() == 'yes':
            combined = dict(promoted, key='sponsorship.now_or_future',
                            question='Will you now or in the future require employment visa sponsorship?',
                            provenance_kind='derived_logical_or',
                            derivation='Future sponsorship Yes implies now OR future Yes; does not establish current sponsorship needs.')
            write(bank / 'global/sponsorship.now_or_future.json', combined)
    for filename, key in [('servicenow-availability-20261018.json', 'availability.summer_2027_window'),
                          ('servicenow-confirmed-20261018/export_control.json', 'export_control.servicenow_named_citizenships_20261018')]:
        source = bank / filename
        if not source.is_file():
            continue
        raw = json.loads(source.read_text())
        constraints = {'period': 'summer_2027'} if key.startswith('availability') else {'exact_question': raw['question']}
        promoted = dict(raw, scope='global', key=key, constraints=constraints, provenance_kind='user_confirmed',
                        original_source={'file': str(source), 'sha256': file_hash(source), 'scope': raw['scope']},
                        reuse_authorization='User approved reuse with original timeframe/question constraints intact.')
        write(bank / 'global' / (key + '.json'), promoted)
    paths = list((base / 'pilots').glob('*/state.json')) + list((base / 'batches').glob('*/queue.json'))
    for path in paths:
        data = json.loads(path.read_text())
        for item in data.get('applications', data.get('items', [])):
            if item.get('state', item.get('status')) == 'submission_confirmed':
                old = {k: item.pop(k) for k in ('blocker', 'reason', 'evidence', 'block_kind', 'needs_user') if k in item}
                if old:
                    item.setdefault('resolved_blockers', []).append(dict(old, resolution='Existing confirmed receipt; migration retires obsolete blocker only.'))
        if 'items' in data:
            data['status'] = 'paused'
            data['halt_reason'] = 'User paused applications for implementation and local tests; explicit resume required.'
        write(path, data)
    path = base / 'operating-policy.json'
    if path.is_file():
        data = json.loads(path.read_text())
        data.pop('pilot_limit', None)
        data.update(execution_paused=True, pause_control='.yapply/execution/control.json',
                    run_limit=20, tool_call_limit=40, browser_seconds_limit=600,
                    active_executor_script=str(Path(__file__).resolve().parent / 'application_supervisor.py'),
                    goal='Finished Yapply pipeline: reuse built backlog, tailor and verify both documents, reuse sourced answers, fill and submit sequentially with confirmed receipts.',
                    executor='codex-supported-host-browser', second_executor='deferred_until_first_executor_live_acceptance')
        write(path, data)
    return {'applied': apply, 'changed': changes, 'backup': str(backup) if apply and changes else None}


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__); p.add_argument('--root', required=True); p.add_argument('--apply', action='store_true')
    a = p.parse_args(); print(json.dumps(migrate(a.root, a.apply), indent=2))
