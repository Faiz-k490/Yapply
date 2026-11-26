// Shared, pure observation -> action contract. This module is never injected.
export const CONTRACT_VERSION = 1;
const secret = /password|passcode|one.?time|verification code|security code|api.?key/i;
const binding = /consent|agree|certify|attest|acknowledg|waiv|indemnif|arbitration|privacy/i;

// Passed to the host's READ-ONLY evaluate API. No event dispatch, setters,
// storage, network, window globals, hidden app state or DOM mutation.
export function readPageDOM() {
  const visible = e => !e.closest('[hidden],[aria-hidden="true"]') &&
    Array.from(e.getClientRects()).some(r => r.width > 0 && r.height > 0);
  const text = e => (e?.innerText || e?.textContent || '').trim();
  // Follow open rendered shadow DOM, never component state. Restrict component
  // traversal to form UI: extension overlays are not employer application data.
  const roots = [document];
  for (let i = 0; i < roots.length; i++) for (const e of roots[i].querySelectorAll('*'))
    if (e.shadowRoot && e.tagName.startsWith('SPL-')) roots.push(e.shadowRoot);
  const all = selector => roots.flatMap(root => Array.from(root.querySelectorAll(selector)));
  const parent = e => e.parentElement || e.getRootNode?.().host || null;
  const ancestor = (e, selector) => { for (let p = e; p; p = parent(p)) if (p.matches?.(selector)) return p; return null; };
  const clean = value => value.replace(/[\u200b-\u200d\u2060]/g, '').replace(/\s*\*\s*:?\s*$/, '').replace(/:$/, '').trim();
  const epic = /(^|\.)epicgames\.com$/.test(new URL(document.URL).hostname);
  const smart = new URL(document.URL).hostname === 'jobs.smartrecruiters.com';

  const labelledBy = e => (e.getAttribute('aria-labelledby') || '').split(/\s+/)
    .map(id => text(e.getRootNode().getElementById?.(id) || document.getElementById(id))).filter(Boolean).join(' ');
  const controls = all('input,select,textarea,[role="combobox"],[role="checkbox"],[role="radio"]')
    .filter(e => (visible(e) || (epic && e.type === 'file' && visible(e.closest('.custom-file-upload')))) &&
      !['hidden', 'submit', 'button', 'reset'].includes(e.type));
  const fields = controls.map(e => {
      const labels = e.labels ? Array.from(e.labels).map(text).join(' ') : '';
      const labelled = labelledBy(e);
      const epicGroup = epic ? e.closest('.phone-country,.phone-number,.field-group') : null;
      const epicLabel = epicGroup?.querySelector('label');
      const group = epicGroup || ancestor(e, 'fieldset,[role="group"],[role="radiogroup"]');
      const groupLabel = group ? (clean(text(epicLabel)) || text(group.querySelector('legend')) || group.getAttribute('aria-label') || labelledBy(group)) : '';
      const label = clean(e.getAttribute('aria-label') || labels || labelled ||
        (epicLabel ? text(epicLabel) : '') || e.getAttribute('placeholder') || '');
      const legacySelect = epic && !!e.closest('.dropdown-autocomplete');
      const type = legacySelect ? 'combobox' : e.getAttribute('role') || e.type || e.tagName.toLowerCase();
      const selected = type === 'combobox' ? (e.closest('.select__value-container')?.querySelector('.select__single-value') || e.closest('.dropdown-autocomplete')?.querySelector('[class$="-singleValue"]')) : null;
      const selectedValues = type === 'combobox' ? Array.from(e.closest('.select__value-container')?.querySelectorAll('.select__multi-value__label') || [])
        .filter(visible).map(text) : [];
      const credential = /password|passcode|one.?time|verification code|security code|api.?key/i.test(label + ' ' + type + ' ' + e.autocomplete);
      let selector = e.id ? (e.getRootNode() === document ? '' : e.tagName.toLowerCase()) + '#' + CSS.escape(e.id) : e.name ? e.tagName.toLowerCase() + '[name=' + JSON.stringify(e.name) + ']' : null;
      if (e.type === 'radio' && e.name) selector += '[value=' + JSON.stringify(e.getAttribute('value')) + ']';
      let uploadSelector = null;
      if (epic && e.type === 'file' && e.name) {
        const candidate = '.custom-file-upload:has(input[name=' + JSON.stringify(e.name) + ']) button';
        if (all(candidate).length === 1 && visible(all(candidate)[0])) uploadSelector = candidate;
      }
      const uploadHost = smart && e.type === 'file' ? ancestor(e, 'spl-dropzone') : null;
      const uploadLabel = uploadHost?.getAttribute('data-test') === 'resume-upload' ? 'Resume' :
        uploadHost?.getAttribute('data-test') === 'apply-with-resume-container' ? 'Autofill from resume' : null;
      const options = e.tagName === 'SELECT' ? Array.from(e.options).filter(o => !o.disabled).map(o => ({label: text(o), value: o.value})) : [];
      return {label: uploadLabel || label, group: groupLabel, selector, uploadSelector, widget: legacySelect ? 'epic-react-select' : null, unique: selector ? all(selector).length === 1 : false,
        type, credential, required: !!e.required || e.getAttribute('aria-required') === 'true' || !!(epicLabel && text(epicLabel).includes('*')),
        invalid: e.getAttribute('aria-invalid') === 'true' || (e.validity ? !e.validity.valid : false),
        disabled: !!e.disabled, readOnly: !!e.readOnly,
        // Presence is enough to inspect a browser-autofilled login. Never return
        // password/code text, length, or a value that could enter evidence.
        credentialPresent: credential ? !!e.value : false,
        value: credential ? '<credential>' : type === 'file' ? '' : ['checkbox', 'radio'].includes(type) ? (e.checked ?? (e.getAttribute('aria-checked') === 'true')) : selectedValues.length ? selectedValues.join(', ') : selected && visible(selected) ? (text(selected.querySelector('.phone-country-name')) || text(selected)) : e.value ?? e.getAttribute('aria-valuetext') ?? text(e),
        ...(selectedValues.length ? {multiple: true, selectedValues} : {}),
        checked: e.checked ?? (e.getAttribute('aria-checked') === 'true'), options,
        // Some read-only host DOM views expose the visible native filename but
        // omit FileList. This fallback proves one displayed file only; never
        // claim it proves every file in a multi-file input.
        files: type === 'file' ? (e.files ? Array.from(e.files).map(f => f.name) :
          (!e.hasAttribute('multiple') && e.value ? [e.value.split(/[\\/]/).pop()] : [])) : []};
    });
  const bodyText = document.body.innerText;
  return {version: 1, url: document.URL, title: document.title,
    readyState: document.readyState,
    // Workday's actual application step is a DIV, not a native form. Use its
    // observed application marker, never an arbitrary container with inputs.
    formPresent: all('form,[role="form"],#form,[data-automation-id="applyFlowPage"]')
      .some(root => visible(root) && controls.some(control => ancestor(control, 'form,[role="form"],#form,[data-automation-id="applyFlowPage"]') === root)) ||
      (smart && !!document.querySelector('[data-test="personal-information"]') && controls.length > 0),
    loading: Array.from(document.querySelectorAll('[aria-busy="true"],[role="progressbar"]')).some(visible),
    headings: [...new Set([...all('h1,h2,h3,h4,h5,h6,[role="heading"]'), ...all('spl-typography-title')].filter(visible).map(text).filter(Boolean))],
    fields, errors: Array.from(document.querySelectorAll('[role="alert"],[aria-live="assertive"]')).filter(visible).map(text).filter(Boolean),
    frames: Array.from(document.querySelectorAll('iframe')).filter(visible).map(e => ({title: e.title, src: e.getAttribute('src') || ''})),
    // Bounded readable page evidence, with all fields separately represented.
    text: bodyText.slice(0, 20000), textTruncated: bodyText.length > 20000};
}

export function gate(page) {
  const gates = [];
  const text = page.text || '';
  if (/this (job|position|posting) (is (no longer|not) available|has (closed|been filled))|no longer accepting applications|job you are looking for is no longer open/i.test(text))
    gates.push({kind: 'posting_closed', blocking: true});
  const password = page.fields.some(f => f.type === 'password');
  const code = page.fields.some(f => /verification code|one.?time|security code/i.test(f.label));
  if (code) gates.push({kind: 'email_code', blocking: true, immediate: true});
  if (password) gates.push({kind: /create (an? )?account|sign up/i.test(page.headings.join(' ')) ? 'needs_account' : 'needs_login', blocking: true});
  if (/please (complete|solve).{0,30}(captcha|verification)|captcha (failed|required)|verify (that )?you are human/i.test(text) ||
      page.frames.some(f => f.activeChallenge === true && /captcha/i.test(f.src)))
    gates.push({kind: 'captcha', blocking: true, immediate: true});
  // An iframe title is not evidence of a displayed challenge. Ashby mounts
  // its challenge frame before submission, including while it is hidden.
  const terms = page.fields.filter(f => /checkbox/.test(f.type) && binding.test(f.label));
  if (terms.some(f => !f.checked)) gates.push({kind: 'binding_terms', blocking: false, fields: terms.map(f => f.label)});
  return {gates, blocked: gates.some(g => g.blocking), captchaInfrastructure: page.frames.some(f => /captcha/i.test(f.src))};
}

export function inspect(page, previous, {expectedHeading, allowBlankForm = false} = {}) {
  const shape = p => JSON.stringify(p.fields.map(f => [f.selector, f.label, f.type, f.value, f.selectedValues, f.files]));
  const headingMatches = !!expectedHeading && page.headings.includes(expectedHeading);
  const usable = page.fields.filter(f => !f.disabled && !f.credential);
  const populated = usable.some(f => typeof f.value === 'string' && f.value.trim() && f.type !== 'file');
  const ready = !!previous && previous.url === page.url && shape(page) === shape(previous) &&
    page.readyState === 'complete' && !page.loading && page.formPresent && headingMatches && usable.length > 0 &&
    (populated || allowBlankForm);
  return {ready, fields: page.fields, errors: page.errors, gates: gate(page),
    reason: ready ? null : 'loading_or_unverified_form_readiness'};
}

export function plan(page, answers) {
  const actions = [], unresolved = [], verified = [];
  for (const field of page.fields) {
    if (field.disabled || field.readOnly || field.credential || field.type === 'file') continue;
    if (binding.test(field.label)) {
      if (field.required && !field.checked) unresolved.push({label: field.label, reason: 'host_terms_check'});
      continue;
    }
    // Answers are exact observed-control mappings with source metadata. Match
    // selector + label so a stale page cannot redirect values to another field.
    const answer = answers.find(a => a.selector === field.selector && a.label === field.label);
    if (!answer?.source) {
      if (field.required || field.invalid) unresolved.push({label: field.label, reason: 'unknown_question'});
      continue;
    }
    if (!field.selector || !field.unique) {
      unresolved.push({label: field.label, reason: 'ambiguous_control'}); continue;
    }
    if (field.multiple) {
      const wanted = Array.isArray(answer.value) ? answer.value : [answer.value];
      if (JSON.stringify([...field.selectedValues].sort()) === JSON.stringify([...wanted].sort())) verified.push(field.label);
      else unresolved.push({label: field.label, reason: 'multi_select_requires_observed_option_review'});
      continue;
    }
    const desired = field.type.startsWith('select') ? field.options.find(o => o.label === answer.value)?.value : answer.value;
    if (field.value === desired) { verified.push(field.label); continue; }
    const action = {selector: field.selector, label: field.label, type: field.type,
      before: field.value, value: answer.value, source: answer.source, widget: field.widget,
      privateReapply: field.value === '<redacted>'};
    if (/date|spinbutton/.test(field.type)) {
      unresolved.push({label: field.label, reason: 'use_observed_calendar_control'}); continue;
    }
    if (field.type === 'select-one' || field.type === 'select-multiple') {
      if (!field.options.some(o => o.label === answer.value)) {
        unresolved.push({label: field.label, reason: 'exact_option_absent'}); continue;
      }
      action.method = 'selectOption';
    } else if (field.type === 'combobox') {
      action.method = 'customOption';
    } else if (['checkbox', 'radio'].includes(field.type)) {
      if (typeof answer.value !== 'boolean') { unresolved.push({label: field.label, reason: 'boolean_required'}); continue; }
      action.method = 'setChecked';
    } else if (['text', 'email', 'tel', 'url', 'number', 'textarea'].includes(field.type)) {
      action.method = 'fill';
    } else {
      unresolved.push({label: field.label, reason: 'unsupported_control'}); continue;
    }
    actions.push(action);
  }
  return {version: CONTRACT_VERSION, url: page.url, actions, unresolved, verified};
}

// The normal execution path: use sourced answers or park the whole row before
// spending browser calls on partial work. Optional unknowns stay empty.
export function formState(page, excludeSelectors = []) {
  const excluded = new Set(excludeSelectors);
  // In-memory checkpoint only; never retain credential contents or page text.
  return JSON.stringify([page.headings, page.formPresent, page.fields.filter(f => !excluded.has(f.selector)).map(f =>
    [f.selector, f.label, f.group, f.type, f.unique, f.required, f.disabled, f.readOnly,
      f.uploadSelector, f.widget, f.credential, f.credential ? '<credential>' : f.value, f.multiple, f.selectedValues, f.options, f.files])]);
}

export function savedPlan(page, resolution) {
  const result = plan(page, resolution.answers || []);
  const blockers = [...(resolution.unresolved || []), ...result.unresolved];
  for (const field of page.fields) {
    if (field.disabled || field.readOnly || field.credential || field.type === 'file') continue;
    const known = (resolution.answers || []).some(a => a.selector === field.selector && a.label === field.label && a.source);
    if (!known && !field.required && field.value !== '' && field.value !== false && field.value != null)
      blockers.push({label: field.label, reason: 'unsourced_prefilled_value'});
  }
  blockers.push(...gate(page).gates.filter(g => g.blocking).map(g => ({reason: g.kind})));
  return {...result, checkpoint: formState(page), strategy: 'saved-only', disposition: blockers.length ? 'skip' : 'fill',
    actions: blockers.length ? [] : result.actions, unresolved: blockers,
    skipped_optional: resolution.skipped_optional || []};
}

export function uploads(page) {
  return page.fields.filter(f => f.type === 'file').map(f => ({label: f.label, selector: f.selector, files: f.files}));
}

export function compact(page, offset = 0, limit = 8) {
  // Paginate rather than silently dropping fields to meet a byte cap.
  return {url: page.url, gates: gate(page), totalFields: page.fields.length,
    fields: page.fields.slice(offset, offset + limit), next: offset + limit < page.fields.length ? offset + limit : null,
    errors: page.errors};
}

// Classify only explicit portal outcomes. Presence of a form is never proof of failure.
export function submissionOutcome(page, attemptId) {
  const text = page.text || '';
  const confirmed = /your application was successfully submitted|thank you for applying|application (has been |was )?submitted successfully/i.test(text);
  const validation = /your form needs corrections/i.test(text) && /missing entry for required field|please enter a valid|is required/i.test(text);
  return {attempt_id: attemptId, url: page.url, observed_at: new Date().toISOString(),
    outcome: confirmed ? 'confirmed' : validation && page.formPresent ? 'validation_rejected' : 'unknown',
    confirmation_present: confirmed, form_present: page.formPresent,
    errors: validation ? (page.errors?.length ? page.errors : [text.slice(text.toLowerCase().indexOf('your form needs corrections'), text.toLowerCase().indexOf('your form needs corrections') + 1000)]) : []};
}
