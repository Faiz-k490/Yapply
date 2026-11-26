"""Live Greenhouse packet and observed-confirmation contracts."""
from pathlib import Path
import json
import re
from urllib.parse import urlsplit
from ..state import ExecutionError, file_hash

BOARD_HOSTS = {'job-boards.greenhouse.io', 'boards.greenhouse.io'}
SOURCE_TYPES = {'profile', 'answer', 'user-confirmed', 'simplify-autofill', 'omitted'}


def validate(packet, root):
    if packet.get('schema_version') != 1 or packet.get('environment') != 'live':
        raise ExecutionError('invalid_live_packet')
    identity = packet.get('identity', {})
    if (not all(isinstance(identity.get(k),str) and identity[k].strip() for k in ('company','role','board','job_id'))
            or not re.fullmatch(r'[a-zA-Z0-9_-]+',identity['board']) or not identity['job_id'].isdigit()):
        raise ExecutionError('invalid_greenhouse_identity')
    u=urlsplit(packet.get('url',''))
    if (u.scheme!='https' or u.hostname not in BOARD_HOSTS or u.username or u.port not in (None,443)
            or u.path!=f"/{identity['board']}/jobs/{identity['job_id']}"):
        raise ExecutionError('live_destination_identity_mismatch')
    workspace=Path(packet.get('workspace','')).resolve()
    if not (workspace/'.yapply/profile.json').is_file() or Path(root).resolve()!=workspace/'.yapply/execution/v2-live':
        raise ExecutionError('dedicated_live_workspace_required')
    if (Path(root)/'.synthetic-yapply-v2').exists():
        raise ExecutionError('synthetic_live_environment_collision')
    answers=packet.get('answers')
    if not isinstance(answers,dict) or not answers:
        raise ExecutionError('incomplete_live_packet')
    for key,a in answers.items():
        if (not isinstance(a,dict) or not a.get('label') or a.get('kind') not in ('text','select','checkbox','multiselect')
                or type(a.get('required')) is not bool or not isinstance(a.get('source'),dict)):
            raise ExecutionError('invalid_live_answer')
        source=a['source'];kind=source.get('type')
        if kind not in SOURCE_TYPES or not source.get('ref') or 'synthetic' in str(source).lower():
            raise ExecutionError('missing_live_provenance')
        if kind in ('profile','answer','user-confirmed'):
            path=Path(source.get('file','')).resolve()
            if kind=='profile':
                if path!=workspace/'.yapply/profile.json':raise ExecutionError('profile_source_outside_workspace')
            elif workspace/'.yapply/execution/answers' not in path.parents:
                raise ExecutionError('answer_source_outside_workspace')
            if not path.is_file() or file_hash(path)!=source.get('sha256'):
                raise ExecutionError('answer_source_changed')
            if kind=='profile':
                raw=json.loads(path.read_text());ref=source['ref']
                if not ref.startswith('identity.'):
                    raise ExecutionError('unsupported_profile_mapping')
                try:
                    for part in ref.split('.'):raw=raw[int(part)] if isinstance(raw,list) else raw[part]
                except (KeyError,TypeError):raise ExecutionError('missing_profile_fact')
                if ref=='identity.name' and key in ('first_name','last_name'):
                    raw=raw.split()[0] if key=='first_name' else ' '.join(raw.split()[1:])
                if raw!=a.get('value'):raise ExecutionError('profile_value_mismatch')
            if kind in ('answer','user-confirmed'):
                raw=json.loads(path.read_text())
                if (raw.get('scope') not in ('global','employer:'+identity['company'],'application:'+packet['slug'])
                        or not raw.get('source') or 'synthetic' in str(raw['source']).lower()):
                    raise ExecutionError('answer_scope_or_value_mismatch')
                if source.get('mapping'):
                    from ..answer_resolver import validate_mapped_answer
                    validate_mapped_answer(raw,a,source)
                elif raw.get('value') != a.get('value'):
                    raise ExecutionError('answer_scope_or_value_mismatch')
        if kind=='simplify-autofill' and not a.get('demographic'):
            raise ExecutionError('simplify_only_for_demographics')
        if a.get('demographic') and kind not in ('simplify-autofill','omitted'):
            raise ExecutionError('demographics_require_observed_autofill')
        if kind=='omitted' and (a.get('required') and not a.get('demographic') or a.get('value') not in ('',None,[])):
            raise ExecutionError('required_answer_missing')
        if a.get('value') is not None and a['kind']=='checkbox' and type(a['value']) is not bool:
            raise ExecutionError('invalid_checkbox')
        if a.get('options') and a.get('value') not in ('',None,[]):
            values=a['value'] if isinstance(a['value'],list) else [a['value']]
            if any(v not in a['options'] for v in values):raise ExecutionError('exact_option_required')
    docs=packet.get('documents',{})
    if not docs.get('resume'):raise ExecutionError('resume_required')
    for kind,doc in docs.items():
        if kind not in ('resume','cover_letter'):raise ExecutionError('unsupported_document')
        path=Path(doc.get('path','')).resolve()
        expected=workspace/'.yapply/applications'/packet['slug']/'output'
        if path.parent!=expected or path.suffix!='.pdf' or not path.is_file() or file_hash(path)!=doc.get('sha256'):
            raise ExecutionError('document_changed_or_outside_application')
    if packet.get('missing'):
        raise ExecutionError('resolve_intake_before_browser')


def validate_receipt(packet, receipt, root):
    u=urlsplit(receipt.get('url',''));identity=packet['identity']
    expected=f"/{identity['board']}/jobs/{identity['job_id']}/confirmation"
    if (u.scheme!='https' or u.hostname not in BOARD_HOSTS or u.path.rstrip('/')!=expected
            or receipt.get('heading','').strip().casefold()!='thank you for applying'
            or receipt.get('identity')!=identity or not receipt.get('observed_at')):
        raise ExecutionError('greenhouse_confirmation_does_not_match')
    for key in ('text','screenshot'):
        evidence=receipt.get(key,{})
        path=Path(evidence.get('path','')).resolve()
        if Path(root).resolve() not in path.parents or not path.is_file() or file_hash(path)!=evidence.get('sha256'):
            raise ExecutionError('confirmation_evidence_changed')
