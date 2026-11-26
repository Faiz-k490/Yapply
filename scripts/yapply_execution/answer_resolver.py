"""Deterministic reuse of scoped, sourced answers across observed question wording.

This module interprets only enumerated question forms. It does not infer personal
facts, broaden answer scope, or use a model. The existing answer files stay the
source of truth; packet validation replays every transformation.
"""
from __future__ import annotations

import calendar
import json
import re
from pathlib import Path

from .common import ExecutionError, digest, file_hash

GRADUATION = 'education.current_degree.expected_graduation_date'
DEGREE_START = 'education.current_degree.start_date'
RELOCATION = 'relocation.us_internships'
NON_COMPETE = 'employment.non_compete'
MONTHS = {name.casefold(): i for i, name in enumerate(calendar.month_name) if name}
MONTHS.update({name.casefold(): i for i, name in enumerate(calendar.month_abbr) if name})
# Explicitly supported option labels for the initial observed Greenhouse pilot.
US_LOCATIONS = {'San Francisco', 'Sunnyvale'}


def normalize(text):
    return ' '.join(text.strip().split()).casefold()


def question_signature(question):
    return digest({k: question.get(k) for k in ('label', 'kind', 'required', 'options', 'context')})


def semantic_key(label):
    text = normalize(label).rstrip(' ?*')
    if re.search(r'\bnot\b|\bwithout\b|\bnever\b', text):
        return None  # Negative or qualified questions need an exact saved answer.
    aliases = {
        NON_COMPETE: {
            'have you entered into a non-compete agreement with a current or prior employer',
            'have you signed a non-compete agreement',
            'are you subject to a non-compete agreement',
        },
        GRADUATION: {
            'expected graduation date', 'anticipated graduation date', 'graduation date',
            'what is your expected graduation date', 'what is your anticipated graduation date',
            'when do you expect to graduate', 'when will you graduate',
            'what is the expected graduation month and year for your current degree',
            'please select and confirm your anticipated graduation date (please note you must be currently enrolled in a program)',
        },
        DEGREE_START: {
            'degree start date', 'current degree start date',
            'what month and year did your current degree begin',
            'when did you start your current degree',
        },
        RELOCATION: {
            'are you willing to relocate anywhere in the united states for an internship',
            'are you willing to relocate within the united states for an internship',
            'select all locations you would be open to being placed for an in-person internship',
        },
    }
    exact = next((key for key, forms in aliases.items() if text in forms), None)
    if exact:
        return exact
    # Do not generalize consent, family or compound personal declarations.
    if re.search(r'\b(relative|family|spouse|criminal|convict|consent|agree to|certify|attest)\b', text):
        return None
    if re.search(r'non[- ]compete', text) and re.search(r'signed|entered|subject', text):
        return NON_COMPETE
    if re.search(r'sponsor(?:ship|ed|ing)?', text):
        present = bool(re.search(r'\b(now|currently|present)\b', text))
        future = bool(re.search(r'\b(future|later|eventually)\b', text))
        if present and future:
            return 'sponsorship.now_or_future'
        if future:
            return 'sponsorship.future'
        if present:
            return 'sponsorship.now'
        return None  # Do not interpret an unspecified time horizon as "now".
    if re.search(r'(legally )?authori[sz]ed.*work|work.*authori[sz]ation', text):
        if re.search(r'citizen|permanent|unrestricted|without|already.*(issued|approved)|paperwork', text):
            return None
        if re.search(r'united states|u\.?s\.?\b|usa\b', text):
            return 'work_authorization.us'
    if re.search(r'(previous|prior|completed|ever had|at least (one|1)).*internship', text):
        if not re.search(r'\b(two|three|[2-9])\b|at our|with us|at this|in (software|finance)', text):
            return 'prior_internship'
    if re.search(r'(availab|commit).*summer 2027|summer 2027.*availab', text):
        if not re.search(r'exact|start date|end date|\b(1[3-9]|[2-9]\d) weeks', text):
            return 'availability.summer_2027_window'
    if re.search(r'previously applied|ever applied|applied.*previous', text):
        return 'employment.previously_applied'
    if re.search(r'government.*(employ|work)|(?:work|employ).*government', text):
        return 'employment.government'
    if re.search(r'\b(ever|previously|formerly|currently)\b', text) and re.search(r'employed|worked|working|employee', text):
        return 'employment.previous_employer'
    if re.search(r'\bdebarred\b|\bdebarment\b', text):
        return 'employment.debarment'
    # The entire named citizenship/residency list is part of the meaning. Other
    # lists, US-person definitions and export-license questions remain distinct.
    if re.search(r'citizen|permanent resident', text):
        countries = ['cuba', 'syria', 'iran', 'north korea', 'crimea', 'donetsk', 'luhansk']
        if all(x in text for x in countries):
            prefix = text.split('cuba')[0]
            suffix = text.split('luhansk', 1)[1]
            if not re.search(r'china|russia|belarus|venezuela|sudan|other countr', text):
                if 'citizen or lawful permanent resident of' in prefix and suffix.startswith(' regions of ukraine'):
                    return 'export_control.servicenow_named_citizenships_20261018'
    return None


def applicable(answer, question):
    """Global storage does not erase the original jurisdiction/time/definition."""
    constraints = answer.get('constraints', {})
    context = question.get('context', {})
    for key, wanted in constraints.items():
        if key == 'exact_question':
            if normalize(question['label']) != normalize(wanted):
                return False
        elif key == 'jurisdiction' and wanted == 'US':
            if context.get(key) != 'US' and not re.search(r'united states|\bu\.?s\.?\b|\busa\b', question['label'], re.I):
                return False
        elif context.get(key) != wanted:
            return False
    return True


def read_answers(workspace, slug, company):
    scopes = {'global', 'employer:' + company, 'application:' + slug}
    result = []
    for path in sorted((Path(workspace) / '.yapply/execution/answers').rglob('*.json')):
        answer = json.loads(path.read_text())
        if (isinstance(answer, dict) and answer.get('scope') in scopes and answer.get('source')
                and 'synthetic' not in str(answer['source']).lower()):
            result.append((path, answer))
    return result


def month_index(raw):
    if not isinstance(raw, str):
        raise ExecutionError('verified_month_year_required')
    match = re.fullmatch(r'(\d{4})-(0[1-9]|1[0-2])', raw)
    if match:
        year, month = map(int, match.groups())
    else:
        match = re.fullmatch(r'([A-Za-z]+) (\d{4})', raw.strip())
        if not match or match[1].casefold() not in MONTHS:
            raise ExecutionError('verified_month_year_required')
        year, month = int(match[2]), MONTHS[match[1].casefold()]
    return year * 12 + month - 1


def option_interval(label):
    """Only explicit month/year bounds; unknown or seasonal labels stay unresolved."""
    date = r'[A-Za-z]+ \d{4}'
    text = label.strip()
    try:
        match = re.fullmatch(f'({date})\\s*[-–—]\\s*({date})', text)
        if match:
            start, end = month_index(match[1]), month_index(match[2])
            if start > end:
                raise ExecutionError('invalid_date_interval')
            return start, end
        match = re.fullmatch(f'Before ({date})', text, re.I)
        if match:
            return float('-inf'), month_index(match[1]) - 1
        match = re.fullmatch(f'({date}) or later', text, re.I)
        if match:
            return month_index(match[1]), float('inf')
        point = month_index(text)
        return point, point
    except ExecutionError:
        raise ExecutionError('unsupported_date_option') from None


def render(answer, question):
    """Return an exact observed value and the named, reproducible transform."""
    raw = answer['value']
    key = semantic_key(question['label'])
    options = question.get('options', [])
    kind = question['kind']
    if not applicable(answer, question):
        raise ExecutionError('answer_context_mismatch')
    if kind in ('select', 'radio') and options and isinstance(raw, (str, bool)):
        text = ('yes' if raw else 'no') if type(raw) is bool else normalize(raw)
        matches = [x for x in options if normalize(x) == text]
        if len(matches) == 1:
            return matches[0], 'exact_option_label'
    if options and raw in options and kind == 'select':
        return raw, 'identity'
    if key in (GRADUATION, DEGREE_START) and answer.get('key') == key:
        point = month_index(raw)
        if kind == 'select' and options:
            intervals = [(label, option_interval(label)) for label in options]
            matches = [label for label, (start, end) in intervals if start <= point <= end]
            if len(matches) != 1:
                raise ExecutionError('date_option_missing_or_ambiguous')
            return matches[0], 'month_interval'
        if kind == 'text':
            return f'{calendar.month_name[point % 12 + 1]} {point // 12}', 'month_year'
        raise ExecutionError('unsupported_date_control')
    if key == RELOCATION and answer.get('key') == RELOCATION and type(raw) is bool:
        if kind == 'multiselect':
            if not raw or not options or not set(options) <= US_LOCATIONS:
                raise ExecutionError('relocation_options_need_review')
            return list(options), 'all_supported_us_locations'
        if kind == 'select' and set(options) == {'Yes', 'No'}:
            return 'Yes' if raw else 'No', 'boolean_yes_no'
        if kind == 'checkbox':
            return raw, 'identity'
        raise ExecutionError('unsupported_preference_control')
    if key == 'availability.summer_2027_window' and answer.get('key') == key and isinstance(raw, str):
        text = normalize(question['label'])
        if (re.fullmatch(r'i confirm my availability for a summer 2027 \(may/june start\) internship[.* ]*', text)
                and re.fullmatch(r'may[–—-]august 2027; available full-time for 12 weeks\. exact start and end dates not specified\.', normalize(raw))
                and kind == 'select'):
            if not options:
                return 'Yes', 'confirmed_may_august_2027_window'
            yes = [x for x in options if normalize(x) == 'yes']
            if len(yes) == 1:
                return yes[0], 'confirmed_may_august_2027_window'
            raise ExecutionError('exact_option_required')
        numbers = set(re.findall(r'\b\d+\b', text))
        if (kind in ('select', 'radio') and numbers <= {'12', '2027'} and 'summer 2027' in text
                and not any(re.search(r'\b' + m + r'\b', text) for m in MONTHS)
                and '12 weeks' in raw and 'full-time' in raw):
            yes = [x for x in options if normalize(x) == 'yes']
            if len(yes) == 1:
                return yes[0], 'confirmed_twelve_week_summer_window'
        if kind == 'text':
            return raw, 'identity'
        raise ExecutionError('exact_availability_window_needs_mapping')
    if (answer.get('kind') == kind and
            ((kind == 'checkbox' and type(raw) is bool) or
             (kind in ('text', 'select') and isinstance(raw, str) and raw.strip()))):
        if options and raw not in options:
            raise ExecutionError('exact_option_required')
        return raw, 'identity'
    raise ExecutionError('saved_answer_control_mismatch')


def resolve(question, stored, slug):
    semantic = semantic_key(question['label'])
    candidates = [(p, a) for p, a in stored if applicable(a, question) and (
                  normalize(a.get('question', '')) == normalize(question['label']) or
                  (semantic and a.get('key') == semantic))]
    if not candidates:
        return None
    direct = [(p, a) for p, a in candidates if a.get('provenance_kind') == 'user_confirmed' and a.get('confirmed_at')]
    if direct:
        latest = max(a['confirmed_at'] for _, a in direct)
        candidates = [(p, a) for p, a in direct if a['confirmed_at'] == latest]
    # An explicit application answer can override a general preference. Conflicts
    # among other applicable answers remain visible instead of silently choosing.
    application = [(p, a) for p, a in candidates if a['scope'] == 'application:' + slug]
    candidates = application or candidates
    resolved = [(p, a, *render(a, question)) for p, a in candidates]
    if len({json.dumps(v, sort_keys=True) for _, _, v, _ in resolved}) != 1:
        raise ExecutionError('conflicting_verified_answers')
    path, answer, value, transform = resolved[-1]
    return value, {
        'type': 'answer', 'ref': answer['scope'] + ':' + answer['key'],
        'file': str(path), 'sha256': file_hash(path),
        'provenance_kind': answer.get('provenance_kind', 'legacy_sourced'),
        'constraints': answer.get('constraints', {}),
        'mapping': {'version': 1, 'question_sha256': question_signature(question),
                    'semantic_key': semantic, 'transform': transform},
    }


def validate_mapped_answer(raw, question, source):
    mapping = source.get('mapping', {})
    if (mapping.get('version') != 1 or mapping.get('question_sha256') != question_signature(question)
            or mapping.get('semantic_key') != semantic_key(question['label'])
            or source.get('ref') != raw['scope'] + ':' + raw['key']):
        raise ExecutionError('answer_mapping_changed')
    if (normalize(raw.get('question', '')) != normalize(question['label']) and
            (not semantic_key(question['label']) or raw.get('key') != semantic_key(question['label']))):
        raise ExecutionError('answer_question_mismatch')
    value, transform = render(raw, question)
    if value != question.get('value') or transform != mapping.get('transform'):
        raise ExecutionError('answer_mapping_value_mismatch')
