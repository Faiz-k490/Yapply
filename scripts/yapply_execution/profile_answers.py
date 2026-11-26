"""Current-chat answer lookup with explicit policy and replayable source hashes.

No browser access or model calls. An authoritative employment record is used only
when the user has explicitly selected that policy; it is never a default.
"""
import json
import re
from pathlib import Path

from .answer_resolver import read_answers, resolve as saved_answer, semantic_key, applicable, render, normalize, month_index
from .common import ExecutionError, file_hash, atomic_json, digest
from .identity import tracker_rows
from .packet import library_selection


def normalized(value):
    return ' '.join(re.findall(r'[a-z0-9]+', value.casefold()))


class ProfileAnswers:
    def __init__(self, workspace, snapshot_path=None, application=None):
        self.root = Path(workspace).resolve()
        self.policy_path = self.root / '.yapply/execution/operating-policy.json'
        self.profile_path = self.root / '.yapply/profile.json'
        self.application = dict(application or {})
        self.snapshot = self.validate_snapshot(snapshot_path) if snapshot_path else None
        self.policy = self.snapshot['policy'] if self.snapshot else json.loads(self.policy_path.read_text())
        self.profile = self.snapshot['profile'] if self.snapshot else json.loads(self.profile_path.read_text())
        self.master_path = self.root / self.policy['master_profile']
        self.master = self.snapshot['master'] if self.snapshot else json.loads(self.master_path.read_text())
        if file_hash(self.master_path) != self.policy['master_profile_sha256']:
            raise ExecutionError('master_profile_changed_refresh_policy')

    def source(self, path, ref):
        return {'file': str(path), 'sha256': file_hash(path), 'ref': ref,
                'policy_sha256': file_hash(self.policy_path)}

    def resolve(self, question, slug, company, affiliates=()):
        # The question itself can supply its period. Never overwrite a caller's
        # different period or broaden an employer/application-scoped answer.
        question = dict(question, context=dict(question.get('context', {})))
        if re.search(r'\bsummer 2027\b', question['label'], re.I):
            question['context'].setdefault('period', 'summer_2027')
        label = question['label']
        if re.search(r'password|passcode|one.time.code|secret|api.key', label, re.I):
            return None
        semantic = semantic_key(label)
        if semantic and question.get('key') and question['key'] != semantic:
            raise ExecutionError('operator_mapping_conflicts_with_question')
        # The document selection is the contact source for this application.
        # Resolve it before generic saved email answers, which may name another
        # variant. Never silently fall back for a selected non-default variant.
        if question.get('key') == 'identity.email':
            if self.application.get('slug', slug) != slug:
                raise ExecutionError('contact_selection_application_mismatch')
            selected_email = self.selected_email()
            if selected_email:
                return self.checked(question, *selected_email)
        stored = ([(Path(a['source_file']), a) for a in self.snapshot['answers']
                   if a['scope'] in ('global', 'application:' + slug, 'employer:' + company)]
                  if self.snapshot else read_answers(self.root, slug, company))
        result = saved_answer(question, stored, slug)
        if result:
            return {'value': result[0], 'source': result[1]}
        key = question.get('key') or semantic
        # A semantic key is an operator mapping of the observed question, not a
        # licence to spread one sponsorship/history answer to other meanings.
        if key:
            matches = [(p, a) for p, a in stored if a.get('key') == key and applicable(a, question)
                       and (semantic == key or normalize(a.get('question', '')) == normalize(label))]
            scoped = [(p, a) for p, a in matches if a['scope'] == 'application:' + slug]
            matches = scoped or matches
            if matches:
                values = {json.dumps(a['value'], sort_keys=True) for _, a in matches}
                if len(values) != 1:
                    raise ExecutionError('conflicting_verified_answers')
                path, raw = matches[-1]
                value, _ = render(raw, question)
                return self.checked(question, value, self.source(path, raw['scope'] + ':' + key))
        identity = self.profile['identity']
        fields = {('contact.' + k): v for k, v in identity.get('address', {}).items()}
        fields.update({('identity.' + k): identity[k] for k in ('name', 'email', 'phone') if k in identity})
        names = identity.get('name', '').split()
        if len(names) == 2:
            fields.update({'identity.first_name': names[0], 'identity.last_name': names[1]})
        for link in identity.get('links', []):
            if isinstance(link, str) and 'linkedin.com/' in link:
                fields['identity.linkedin'] = link
            if isinstance(link, str) and 'github.com/' in link:
                fields['identity.github'] = link
        if key in fields:
            value = fields[key]
            options = question.get('options', [])
            if key == 'contact.country' and value == 'US' and options:
                names = {'us', 'usa', 'united states', 'united states of america'}
                matches = [x for x in options if normalized(x) in names]
                if len(matches) != 1:
                    raise ExecutionError('exact_country_option_required')
                value = matches[0]
            if key == 'contact.state' and options and value not in options:
                # Match observed explicit postal-code labels without fuzzy name
                # matching. Full state names require their standard expansion.
                states = dict(pair.split(':', 1) for pair in (
                    'AL:Alabama|AK:Alaska|AZ:Arizona|AR:Arkansas|CA:California|CO:Colorado|CT:Connecticut|DE:Delaware|DC:District of Columbia|FL:Florida|GA:Georgia|HI:Hawaii|ID:Idaho|IL:Illinois|IN:Indiana|IA:Iowa|KS:Kansas|KY:Kentucky|LA:Louisiana|ME:Maine|MD:Maryland|MA:Massachusetts|MI:Michigan|MN:Minnesota|MS:Mississippi|MO:Missouri|MT:Montana|NE:Nebraska|NV:Nevada|NH:New Hampshire|NJ:New Jersey|NM:New Mexico|NY:New York|NC:North Carolina|ND:North Dakota|OH:Ohio|OK:Oklahoma|OR:Oregon|PA:Pennsylvania|RI:Rhode Island|SC:South Carolina|SD:South Dakota|TN:Tennessee|TX:Texas|UT:Utah|VT:Vermont|VA:Virginia|WA:Washington|WV:West Virginia|WI:Wisconsin|WY:Wyoming').split('|'))
                wanted = states.get(value) if identity.get('address', {}).get('country') == 'US' else None
                matches = [x for x in options if wanted and normalized(x) == normalized(wanted)]
                if len(matches) != 1:
                    raise ExecutionError('exact_state_option_required')
                value = matches[0]
            return self.checked(question, value, self.source(self.profile_path, key))
        education = self.education_answer(question, slug, company, affiliates)
        if education:
            return education
        excluded = re.search(r'relative|family|spouse|criminal|convict|consent|attest|certify|agree to|terminated|fired|will you', label, re.I)
        if excluded:
            return None
        if key == 'employment.previously_applied':
            # A tracker match establishes existence, not the date or details of an
            # earlier application. Missing historical coverage does not mean No.
            if re.search(r'past \d|last \d|within|this (role|position)|this requisition', label, re.I):
                return None
            for row, path in tracker_rows(self.root):
                if normalized(row.get('company', '')) == normalized(company) and row.get('status') in ('applied', 'interviewing', 'rejected', 'offer'):
                    return self.checked(question, 'Yes', self.source(path, 'prior_application:' + row['slug']))
            if self.policy.get('application_history_complete') is True:
                return self.checked(question, 'No', self.source(self.policy_path, 'complete_application_history'))
            return None
        if self.policy.get('past_events_record_authoritative') and key in (
                'employment.non_compete', 'employment.government', 'employment.debarment'):
            events = self.master.get('_past_events', {})
            if key in events:
                return self.checked(question, events[key], self.source(self.master_path, key))
            # Public-university work can count in a broad government question.
            # An employer-specific saved declaration still takes precedence above.
            if key == 'employment.government' and re.search(r'universit|public sector|government', json.dumps(self.master), re.I):
                return None
            if key == 'employment.non_compete' and re.search(r'non[- ]compete', json.dumps(self.master), re.I):
                return None
            if key == 'employment.debarment' and re.search(r'debar', json.dumps(self.master), re.I):
                return None
            return self.checked(question, 'No', self.source(self.master_path, 'authoritative_past_events:' + key))
        if key == 'employment.previous_employer':
            if (not re.search(r'previous|ever|former|currently', label, re.I)
                    or not re.search(r'employ|work(?:ed|ing)?\b', label, re.I)
                    or re.search(r'relative|family|terminated|fired', label, re.I)):
                return None
            if not self.policy.get('employment_record_authoritative'):
                return None
            if re.search(r'affiliate|subsidiar', label, re.I) and not affiliates:
                return None
            requested = [normalized(x) for x in (company, *affiliates)]
            if not all(requested):
                return None
            employers = self.policy.get('employment_registry', [])
            master_text = normalized(json.dumps(self.master))
            for employer in employers:
                if normalized(employer) not in master_text:
                    raise ExecutionError('employment_registry_not_in_master')
            # Whole company names, with token boundaries; never fuzzy substrings
            # such as Applied Materials versus Alabama Materials Institute.
            def same(a, b):
                return a == b or (' ' + a + ' ') in (' ' + b + ' ') or (' ' + b + ' ') in (' ' + a + ' ')
            if any(same(name, normalized(e)) for name in requested for e in employers):
                # An existing employer may require dates/full-time status. Do not
                # silently answer a narrower question from a broad match.
                return None
            return self.checked(question, 'No', self.source(self.master_path, 'authoritative_employment_record'))
        return None

    def selected_email(self):
        family = self.application.get('family')
        variant = self.application.get('contact_variant', 'default')
        if not family:
            if variant != 'default':
                raise ExecutionError('contact_variant_requires_document_family')
            return None
        library, selected, _ = library_selection(self.root, self.application)
        email = selected.get('email')
        if not isinstance(email, str) or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
            raise ExecutionError('saved_document_contact_email_missing_skip')
        source = self.source(Path(library['path']), f'families.{family}.variants.{variant}.email')
        return email, dict(source, family=family, contact_variant=variant)

    def education_answer(self, question, slug, company, affiliates):
        """Project explicit current-degree facts, without inventing new facts."""
        label = normalized(question['label'])
        aliases = {'school': 'school', 'university': 'school', 'degree': 'degree',
                   'discipline': 'discipline', 'major': 'discipline',
                   'undergraduate gpa': 'gpa'}
        key = aliases.get(label)
        component = {'start date year': ('degree start date', 'year'),
                     'end date year': ('expected graduation date', 'year'),
                     'start date month': ('degree start date', 'month'),
                     'end date month': ('expected graduation date', 'month')}.get(label)
        cohort = re.fullmatch(r"i m a current student aiming to complete my degree in either fall (\d{4}) or spring (\d{4})", label)
        if not key and not component and not cohort:
            return None
        if question.get('context', {}).get('education_index', 0) != 0:
            return None  # Never fill a second education record with the first.
        if component and not question.get('context', {}).get('education_record'):
            return None  # Employment dates have the same labels on some ATSes.
        entries = [(i, j, entry) for i, section in enumerate(self.master.get('sections', []))
                   if section.get('type') == 'education'
                   for j, entry in enumerate(section.get('entries', []))]
        if len(entries) != 1:
            return None  # Multiple degrees need an explicit current record.
        i, j, entry = entries[0]
        ref = f'sections[{i}].entries[{j}]'
        school = re.split(r'\s+[—–]\s+', entry.get('title', ''), maxsplit=1)[0].strip()
        subtitle = entry.get('subtitle', '')
        degree = re.match(r'(B\.S\.|B\.A\.|M\.S\.|M\.A\.|Ph\.D\.)\s+in\s+([^·|]+)', subtitle)
        names = {'B.S.': 'Bachelor of Science', 'B.A.': 'Bachelor of Arts',
                 'M.S.': 'Master of Science', 'M.A.': 'Master of Arts', 'Ph.D.': 'Doctor of Philosophy'}
        values = {'school': school}
        if degree:
            values.update(degree=names[degree[1]], discipline=degree[2].strip())
        gpa = re.search(r'\bGPA\s+(\d(?:\.\d+)?)\b', subtitle)
        if gpa: values['gpa'] = gpa[1]
        source = self.source(self.master_path, ref)
        if component or cohort:
            date_label = component[0] if component else 'expected graduation date'
            date = self.resolve(dict(label=date_label, kind='text', options=[],
                                     context=question.get('context', {})), slug, company, affiliates)
            if not date:
                if date_label == 'expected graduation date':
                    expected = re.fullmatch(r'Expected\s+([A-Za-z]+\s+\d{4})', entry.get('date', ''))
                    if not expected: return None
                    date = {'value': expected[1], 'source': self.source(self.master_path, ref + '.date')}
                else:
                    facts = self.master.get('_application_facts', {})
                    if not facts.get('degree_start_month') or not facts.get('degree_start_year'): return None
                    date = {'value': f"{facts['degree_start_month']} {facts['degree_start_year']}",
                            'source': self.source(self.master_path, '_application_facts.degree_start')}
            point = month_index(date['value']); year, month = point // 12, point % 12 + 1
            source = dict(date['source'], projection=component[1] if component else 'enrollment_and_graduation_cohort')
            if component:
                import calendar
                value = str(year) if component[1] == 'year' else (
                    str(month) if question.get('context', {}).get('numeric_month') else calendar.month_name[month])
            else:
                enrolled = [f for f in self.profile.get('facts', []) if f.get('category') == 'education'
                            and school.casefold() in f.get('statement', '').casefold()
                            and re.search(r'currently enrolled|current student|\b(freshman|sophomore|junior|senior)\b', f.get('statement', ''), re.I)]
                if not enrolled: return None
                fall, spring = map(int, cohort.groups())
                if (year == fall and 9 <= month <= 11) or (year == spring and 3 <= month <= 5):
                    value = 'Yes'
                elif year not in (fall, spring):
                    value = 'No'
                else:
                    return None  # Do not guess academic-season boundary months.
                source['enrollment'] = self.source(self.profile_path, enrolled[0]['id'])
        else:
            value = values.get(key)
            if not value: return None
        options = question.get('options', [])
        if options:
            accepted = {normalized(value)}
            if key == 'degree' and degree:
                accepted.add(normalized(degree[1]))
                if degree[1] in ('B.S.', 'B.A.'): accepted.add(normalized("Bachelor's Degree"))
                if degree[1] in ('M.S.', 'M.A.'): accepted.add(normalized("Master's Degree"))
            if key == 'school': accepted.add(normalized('The ' + value))
            exact = [o for o in options if normalized(o) == normalized(value)]
            matches = exact or [o for o in options if normalized(o) in accepted]
            if len(matches) != 1: raise ExecutionError('exact_education_option_required')
            value = matches[0]
        return self.checked(question, value, source)

    def resolve_page(self, page, slug, company, context=None, affiliates=(), source=None):
        """Map every relevant observed control, including already-filled values."""
        aliases = {'full name': 'identity.name', 'name': 'identity.name', 'first name': 'identity.first_name',
                   'last name': 'identity.last_name', 'email': 'identity.email', 'email address': 'identity.email',
                   'confirm your email': 'identity.email', 'confirm email': 'identity.email',
                   'phone': 'identity.phone', 'phone number': 'identity.phone', 'city': 'contact.city',
                   'location city': 'contact.city', 'current city': 'contact.city',
                   'country': 'contact.country', 'country of residence': 'contact.country',
                   'state': 'contact.state', 'state province': 'contact.state',
                   'address line 1': 'contact.street', 'street address': 'contact.street',
                   'postal code': 'contact.postal_code', 'zip code': 'contact.postal_code',
                   'linkedin': 'identity.linkedin', 'linkedin profile': 'identity.linkedin',
                   'github': 'identity.github', 'github profile': 'identity.github'}
        answers, unresolved, skipped_optional = [], [], []
        for field in page.get('fields', []):
            if field.get('credential') or field.get('disabled') or field.get('readOnly') or field['type'] == 'file':
                continue
            label = field['group'] if field['type'] == 'radio' and field.get('group') else field['label']
            kind = 'select' if field['type'] in ('select-one', 'combobox', 'radio') else ('checkbox' if field['type'] == 'checkbox' else 'text')
            options = [x['label'] for x in field.get('options', [])]
            if field['type'] == 'radio':
                options = [f['label'] for f in page['fields'] if f['type'] == 'radio' and f.get('group') == field.get('group')]
            question = dict(label=label, kind=kind, required=field.get('required', False), options=options, context=context or {})
            education_control = re.fullmatch(r'(?:input|select)?#(?:school|degree|discipline|start-year|end-year|start-month|end-month)--(\d+)', field.get('selector') or '')
            epic_education = re.fullmatch(r'input\[name="educations\[(\d+)\]\.(?:start_date|end_date)\.(?:year|month)"\]', field.get('selector') or '')
            if epic_education:
                question['context'] = dict(question['context'], education_record=True, education_index=int(epic_education[1]))
                if field['type'] == 'number' and field['selector'].endswith('.month"]'):
                    question['context']['numeric_month'] = True
            if education_control:
                question['context'] = dict(question['context'], education_record=True, education_index=int(education_control[1]))
            key = aliases.get(normalized(label))
            if key: question['key'] = key
            try:
                result = self.resolve(question, slug, company, affiliates)
                if not result and source and re.search(r'how did you hear|source of (this|your) application', label, re.I):
                    if source['value'] in options or kind == 'text':
                        result = source
            except ExecutionError as exc:
                result = None
                reason = str(exc)
            else:
                reason = 'unknown_question'
            if result:
                value = result['value'] == field['label'] if field['type'] == 'radio' else result['value']
                answers.append(dict(selector=field['selector'], label=field['label'], value=value, source=result['source'],
                                    option_pending=kind == 'select' and not options))
            elif field.get('required') or field.get('invalid') or field.get('value') not in (None, '', False):
                unresolved.append({'label': label, 'reason': reason})
            else:
                skipped_optional.append(label)
        # Missing required facts stop this row before any partial filling. The
        # caller records one blocker and selects the next pending application.
        return {'answers': answers, 'unresolved': unresolved, 'skipped_optional': skipped_optional,
                'disposition': 'skip' if unresolved else 'fill', 'url': page['url']}

    def compile(self):
        """One per-run input file with original scope, constraints and provenance.

        The host reads this once. A fresh compile/validation is required after an
        answer or profile edit; the snapshot is not a new factual authority.
        """
        paths = [self.policy_path, self.profile_path, self.master_path]
        answers = []
        for path in sorted((self.root / '.yapply/execution/answers').rglob('*.json')):
            if path.name == 'snapshot.json':
                continue
            raw = json.loads(path.read_text())
            if not isinstance(raw, dict) or not raw.get('scope') or not raw.get('source'):
                continue
            if re.search(r'password|passcode|one.time.code|secret|api.key', raw.get('key', '') + ' ' + raw.get('question', ''), re.I):
                raise ExecutionError('credentials_not_allowed_in_answer_bank')
            answers.append(dict(raw, source_file=str(path), source_sha256=file_hash(path)))
            paths.append(path)
        history, history_paths = [], []
        for row, path in tracker_rows(self.root):
            history.append({k: row.get(k) for k in ('slug', 'company', 'role', 'requisition', 'url', 'status', 'applied_on')})
            history_paths.append(path)
        snapshot = {'schema_version': 3, 'identity': self.profile['identity'],
                    'education': [f for f in self.profile.get('facts', []) if 'education' in str(f.get('category', '')).lower()],
                    'profile': self.profile, 'master': self.master, 'preferences': self.profile.get('preferences', {}),
                    'policy': self.policy, 'answers': answers, 'application_history': history,
                    'policy_source': str(self.policy_path),
                    'policy_facts_sha256': self.policy_facts_hash(self.policy),
                    # Tracker updates do not change personal facts. Live history
                    # and duplicate checks already read the current trackers.
                    'history_sources': {str(p): file_hash(p) for p in sorted(set(history_paths))},
                    'answer_bank_files': sorted(str(p) for p in (self.root / '.yapply/execution/answers').rglob('*.json') if p.name != 'snapshot.json'),
                    'sources': {str(p): file_hash(p) for p in sorted(set(paths))}}
        destination = self.root / '.yapply/execution/answers/snapshot.json'
        atomic_json(destination, snapshot)
        return {'path': str(destination), 'sha256': file_hash(destination),
                'answers': len(answers), 'sources': len(snapshot['sources'])}

    @staticmethod
    def policy_facts_hash(policy):
        # Pause authority is checked live by the supervisor. Only this one
        # operational flag is excluded; unknown/new policy fields remain pinned.
        return digest({k: v for k, v in policy.items() if k != 'execution_paused'})

    @staticmethod
    def validate_snapshot(path):
        data = json.loads(Path(path).read_text())
        current = sorted(str(p) for p in Path(path).parent.rglob('*.json') if p.name != 'snapshot.json')
        if current != data.get('answer_bank_files', []):
            raise ExecutionError('answer_snapshot_stale_recompile')
        for source, wanted in data['sources'].items():
            if data.get('schema_version') == 3 and source == data.get('policy_source'):
                if (not Path(source).is_file()
                        or ProfileAnswers.policy_facts_hash(json.loads(Path(source).read_text())) != data['policy_facts_sha256']
                        or ProfileAnswers.policy_facts_hash(data['policy']) != data['policy_facts_sha256']):
                    raise ExecutionError('answer_snapshot_stale_recompile')
                continue
            if not Path(source).is_file() or file_hash(source) != wanted:
                raise ExecutionError('answer_snapshot_stale_recompile')
        return data

    def save_answer(self, answer):
        """Explicit scope and provenance; new declarations never default global."""
        if not all(answer.get(k) for k in ('key', 'question', 'kind', 'scope', 'source', 'provenance_kind')) or 'value' not in answer:
            raise ExecutionError('answer_scope_semantics_and_source_required')
        if not re.fullmatch(r'global|(?:employer|application):[^\n]+', answer['scope']):
            raise ExecutionError('explicit_answer_scope_required')
        if re.search(r'password|passcode|one.time.code|secret|api.key', answer['key'] + ' ' + answer['question'], re.I):
            raise ExecutionError('credentials_not_allowed_in_answer_bank')
        if answer['scope'] == 'global' and not answer.get('constraints') and not semantic_key(answer['question']):
            raise ExecutionError('global_answer_requires_equivalent_semantics_or_exact_question_constraint')
        if answer['provenance_kind'] == 'user_confirmed' and not answer.get('confirmed_at'):
            raise ExecutionError('direct_answer_confirmation_time_required')
        name = digest({k: answer.get(k) for k in ('key', 'scope', 'question', 'constraints')})
        path = self.root / '.yapply/execution/answers/saved' / (name + '.json')
        if path.exists():
            old = json.loads(path.read_text())
            history = self.root / '.yapply/execution/answer-history' / (name + '-' + file_hash(path) + '.json')
            atomic_json(history, old)
        atomic_json(path, answer)
        return {'path': str(path), 'sha256': file_hash(path), 'scope': answer['scope']}

    @staticmethod
    def checked(question, value, source):
        options = question.get('options', [])
        if options and value not in options:
            raise ExecutionError('exact_option_required')
        if question['kind'] == 'checkbox' and type(value) is not bool:
            raise ExecutionError('answer_control_mismatch')
        return {'value': value, 'source': source}
