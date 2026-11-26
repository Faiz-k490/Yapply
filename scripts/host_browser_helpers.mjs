// The host passes a cua_repl Tab. No driver, network, hidden page state, or polling.
export async function collapseSimplify(tab) {
  const state = await tab.getAXState({emit: false, disableDiffing: true});
  const match = state.match(/(?:^|\n)\s*(\d+) button Description: Collapse, ID: close-button/);
  if (match) await tab.click(Number(match[1]));
}

export const EXECUTOR_REVISION = '20261026-forms-v4';

export function simplifyStatus(state, buttonText = '') {
  // A stale completion message must never outrank a currently running pass.
  if (/autofill (?:running|in progress|started)|autofilling|(?:stop|cancel) autofill/i.test(state)) return 'pending';
  if (/autofill (failed|error)|unable to autofill/i.test(state)) return 'failed';
  if (/(?:^|\n)\s*(?:\d+\s+)?(?:text\s+)?Autofill complete[!.]?\s*(?:\n|$)/im.test(state) || /\bRun Autofill Again\b/i.test(buttonText)) return 'complete';
  if (/^(?:⚡\s*)?Autofill this page[!.]?$/i.test(buttonText.trim())) return 'idle';
  return 'pending';
}

export async function readSimplifyStatus(tab, state) {
  state ??= await tab.getAXState({emit: false, disableDiffing: true});
  const status = simplifyStatus(state);
  if (status !== 'pending' || !/button Description: Autofill this page, ID: fill-button/.test(state)
      || /autofill (?:running|in progress|started)|autofilling|(?:stop|cancel) autofill/i.test(state)) return status;
  // The extension keeps aria-label="Autofill this page" even when its visible
  // button says "Run Autofill Again". Read only that observed, enabled control.
  try {
    const button = tab.playwright.getByRole('button', {name: 'Autofill this page', exact: true}).filter({visible: true});
    if (await button.count() === 1 && await button.isEnabled()) return simplifyStatus(state, await button.innerText());
  } catch { /* Unavailable/changed extension UI cannot establish completion. */ }
  return 'pending';
}

export function simplifySourceRedirect(before, after) {
  if (!before || !after || before === after) return false;
  const old = new URL(before), current = new URL(after);
  if (old.origin !== current.origin || old.pathname !== current.pathname || old.hash !== current.hash) return false;
  const sourceKeys = new Set(['utm_source', 'utm_medium', 'utm_campaign', 'gh_src', 'source', 'src', 'ref']);
  const keys = new Set([...old.searchParams.keys(), ...current.searchParams.keys()]);
  let changed = false;
  for (const key of keys) {
    if (JSON.stringify(old.searchParams.getAll(key)) === JSON.stringify(current.searchParams.getAll(key))) continue;
    if (!sourceKeys.has(key) || current.searchParams.getAll(key).length !== 1 || !/simplify/i.test(current.searchParams.get(key))) return false;
    changed = true;
  }
  return changed;
}

export async function autofillSimplify(tab) {
  const page = await tab.playwright.domSnapshot();
  if ((/checkbox .*\b(?:agree|consent)\b/i.test(page) && /waiv|indemnif|binding arbitration/i.test(page)) ||
      /I agree that I will not disclose|By clicking.{0,100}Submit Application.{0,250}agree to the terms/is.test(page)) {
    return {status: 'binding_terms_manual_fields_only'};
  }
  let state = await tab.getAXState({emit: false, disableDiffing: true});
  const show = state.match(/(?:^|\n)\s*(\d+) button Show fill prompt/);
  if (show) {
    await tab.click(Number(show[1]));
    state = await tab.getAXState({emit: false, disableDiffing: true});
  }
  let fill = state.match(/(?:^|\n)\s*(\d+) button Description: Autofill this page, ID: fill-button/);
  const review = state.match(/(?:^|\n)\s*(\d+) button Collapse autofill review/);
  if (!fill && review) {
    await tab.click(Number(review[1]));
    state = await tab.getAXState({emit: false, disableDiffing: true});
    fill = state.match(/(?:^|\n)\s*(\d+) button Description: Autofill this page, ID: fill-button/);
  }
  if (!fill) {
    const status = await readSimplifyStatus(tab, state);
    return {status: status === 'complete' ? 'review_existing_autofill' : status === 'failed' ? 'failed'
      : /autofill (?:running|in progress|started)|autofilling|(?:stop|cancel) autofill/i.test(state) ? 'pending' : 'unavailable'};
  }
  if (await readSimplifyStatus(tab, state) === 'complete') return {status: 'review_existing_autofill', attempted: false};
  await tab.click(Number(fill[1]));
  const status = await readSimplifyStatus(tab);
  return {status: status === 'idle' ? 'pending' : status, attempted: true};
}

export async function chooseFiles(tab, button, files, beforeWrite = () => {}) {
  if (await button.count() !== 1 || !(await button.isEnabled())) throw Error('unique_upload_button_required');
  beforeWrite();
  // Attach rejection handlers to both operations immediately. A failed click
  // must not leave an unhandled chooser promise that resets the host session.
  const [chooser] = await Promise.all([
    tab.playwright.waitForEvent('filechooser', {timeoutMs: 10000}), button.click()
  ]);
  if (files.length > 1 && !chooser.isMultiple()) throw Error('multiple_upload_not_supported');
  beforeWrite();
  await chooser.setFiles(files);
}

export async function chooseWorkdayOption(tab, observedGroupName, value) {
  await tab.playwright.getByRole('group', {name: observedGroupName, exact: true}).getByRole('button').click();
  const options = await tab.playwright.getByRole('option').evaluateAll(elements => elements.map(e => e.textContent.trim()));
  if (!options.includes(value)) throw new Error('Expected exact option absent: ' + JSON.stringify(options));
  await tab.playwright.getByRole('option', {name: value, exact: true}).click();
}

export async function auditWorkdayContact(tab, identity) {
  const page = await tab.playwright.domSnapshot();
  const observed = new Set(Array.from(page.matchAll(/- textbox "([^"]+)"/g), m => m[1]));
  const address = identity.address || {};
  const values = {'Email': identity.email, 'Phone Number': identity.phone,
    'Address Line 1': address.street, 'City': address.city, 'Postal Code': address.postal_code};
  const names = identity.name.trim().split(/\s+/);
  if (names.length === 2) Object.assign(values, {'First Name': names[0], 'Last Name': names[1]});
  const corrected = [], reappliedPrivateFields = [];
  for (const [label, wanted] of Object.entries(values)) {
    if (!observed.has(label) || !wanted) continue;
    const field = tab.playwright.getByRole('textbox', {name: label, exact: true});
    const current = await field.evaluate(element => element.value);
    if (current === '<redacted>') {
      // A privacy-masked value cannot establish a discrepancy. Reapply the
      // authorized source value without claiming that autofill was wrong.
      await field.fill(wanted);
      reappliedPrivateFields.push(label);
      continue;
    }
    const comparable = value => label === 'Phone Number' ? value.replace(/\D/g, '') : value.trim();
    if (comparable(current) !== comparable(wanted)) {
      await field.fill(wanted);
      corrected.push(label);
    }
  }
  return {corrected, reappliedPrivateFields};
}

// Load updates from a freshly built versioned bundle between applications.
// The host's file-module loader does not support query-string cache busting.
import {readPageDOM, gate, inspect, plan, savedPlan, formState, uploads, compact} from './yapply_execution/routines/page.mjs';
export {gate, inspect, plan, savedPlan, uploads, compact};

export async function observe(tab) {
  return tab.playwright.evaluate(readPageDOM);
}

// guard is the host's freshly obtained supervisor gate result, bound to this
// run/slug/owner. The host obtains it outside the browser; this module has no
// subprocess, network, browser driver or direct page-mutation escape hatch.
export class CodexExecutor {
  constructor(tab, {run, slug, owner, guard, strategy = 'saved-only'}) {
    if (!run || !slug || !owner || typeof guard !== 'function') throw Error('owned_guard_required');
    Object.assign(this, {tab, run, slug, owner, guard, strategy});
    this.previous = null; this.usedAttempts = new Set(); this.simplified = new Set(); this.autofillRetried = new Set();
  }
  requireSavedPlan(actionPlan) {
    if (this.strategy === 'saved-only' && (actionPlan.strategy !== 'saved-only' ||
        actionPlan.disposition !== 'fill' || actionPlan.unresolved?.length || typeof actionPlan.checkpoint !== 'string'))
      throw Error('saved_answers_incomplete_block_and_move_on');
  }
  async authorize() {
    const receipt = await this.guard({event: 'gate'});
    if (!receipt?.allowed || receipt.run !== this.run || receipt.slug !== this.slug || receipt.owner !== this.owner ||
        !Number.isFinite(Date.parse(receipt.at)) || Math.abs(Date.now() - Date.parse(receipt.at)) > 60000)
      throw Error('fresh_matching_supervisor_gate_required');
    if (receipt.execution_strategy === 'saved-only' && this.strategy !== 'saved-only')
      throw Error('workspace_requires_saved_only_execution');
    return receipt;
  }
  async inspect(options) {
    if (this.autofillPending) {
      const status = await readSimplifyStatus(this.tab);
      if (status === 'pending' || status === 'idle') {
        this.ready = false;
        if (status === 'idle') {
          const current = await observe(this.tab);
          if (!current.loading && simplifySourceRedirect(this.autofillStartedURL, current.url)) {
            this.autofillPending = false; this.previous = null;
            const retryAllowed = !this.autofillRetried.has(this.autofillPageKey);
            this.autofillRetryKey = retryAllowed ? this.autofillPageKey : null;
            return {ready: false, reason: 'autofill_navigation_interrupted', retryAllowed, page: current};
          }
        }
        if (++this.autofillChecks >= 3) throw Error('autofill_not_settled_reinspect_before_recovery');
        return {ready: false, reason: 'autofill_in_progress', remainingChecks: 3 - this.autofillChecks};
      }
      this.autofillPending = false;
      this.previous = null; // two stable observations after extension activity
    }
    const current = await observe(this.tab);
    const result = inspect(current, this.previous, options);
    this.previous = current;
    this.ready = result.ready;
    return {page: current, ...result};
  }
  async simplify() {
    if (this.strategy === 'saved-only') return {status: 'disabled_use_saved_answers'};
    const page = await observe(this.tab);
    const location = new URL(page.url);
    const key = location.origin + location.pathname + ':' + page.headings.join('|');
    const retry = this.autofillRetryKey === key && !this.autofillRetried.has(key);
    if (this.simplified.has(key) && !retry) return {status: 'already_tried_this_page'};
    if (gate(page).blocked) return {status: 'blocked', ...gate(page)};
    await this.authorize();
    if (retry) this.autofillRetried.add(key);
    this.autofillRetryKey = null;
    this.simplified.add(key);
    if (typeof this.tab.getAXState !== 'function') return {status: 'extension_unavailable'};
    this.ready = false;
    this.autofillStartedURL = page.url; this.autofillPageKey = key;
    const result = await autofillSimplify(this.tab);
    this.autofillPending = result.status === 'pending';
    this.autofillChecks = 0;
    this.previous = null;
    return result;
  }
  // Compose before acquiring a gate. Calling this one-shot closure performs
  // authorization and dispatch together; no caller/model planning in between.
  prepareGroup(actionPlan, {uploads = []} = {}) {
    this.requireSavedPlan(actionPlan);
    this.validateGroup(actionPlan, uploads);
    const prepared = JSON.parse(JSON.stringify({actionPlan, uploads}));
    let used = false;
    return async () => {
      if (used) throw Error('prepared_group_already_dispatched');
      used = true; // partial failures cannot replay the same closure
      return this.apply(prepared.actionPlan, {uploads: prepared.uploads});
    };
  }
  validateGroup(actionPlan, attachments) {
    const actions = actionPlan.actions || [];
    // The group is explicitly independent. A control that changes another
    // control's meaning/options belongs in its own group, followed by inspection.
    if (actions.length + attachments.length < 1 || actions.length + attachments.length > 20 ||
        new Set([...actions, ...attachments].map(a => a.selector)).size !== actions.length + attachments.length ||
        actions.some(a => !['fill', 'selectOption', 'setChecked', 'customOption'].includes(a.method)) ||
        attachments.some(a => !a.selector || !a.label || !Array.isArray(a.files) || !a.files.length || a.files.some(f => typeof f !== 'string' || !f)))
      throw Error('bounded_independent_group_required');
  }
  checkWriteReceipt(receipt) {
    if (!Number.isFinite(Date.parse(receipt.at)) || Math.abs(Date.now() - Date.parse(receipt.at)) > 60000)
      throw Error('batch_gate_expired');
  }
  async apply(actionPlan, {uploads: attachments = []} = {}) {
    this.requireSavedPlan(actionPlan);
    if (!this.ready) throw Error('settled_form_required');
    this.validateGroup(actionPlan, attachments);
    this.ready = false; // any partial write or exception requires a new checkpoint
    // Separate primitive accounting from reported host calls. Counts include
    // attempted reads/writes and remain available after a failure; never values.
    const metrics = this.lastGroupMetrics = {authorizations: 0, observations: 0,
      readPrimitives: 0, writePrimitives: 0, authorizationAt: null, firstWriteAt: null};
    metrics.authorizations++;
    const receipt = await this.authorize();
    metrics.authorizationAt = receipt.at;
    const read = async fn => { metrics.readPrimitives++; return fn(); };
    const snapshot = async () => { metrics.observations++; return read(() => observe(this.tab)); };
    const write = async fn => {
      this.checkWriteReceipt(receipt);
      metrics.firstWriteAt ??= new Date().toISOString();
      metrics.writePrimitives++;
      return fn();
    };
    const before = await snapshot();
    if (before.url !== actionPlan.url || gate(before).blocked || before.loading || before.readyState !== 'complete')
      throw Error('page_changed_or_blocked');
    if (actionPlan.checkpoint && formState(before) !== actionPlan.checkpoint)
      throw Error('stale_action_plan_reinspect');
    // Validate EVERY member before the first mutation, including protected or
    // already-populated controls. No per-field observations or authorizations.
    const validated = actionPlan.actions.map(action => {
      const matches = before.fields.filter(f => f.selector === action.selector && f.label === action.label);
      const field = matches[0];
      if (matches.length !== 1 || !field.unique || field.value !== action.before)
        throw Error('stale_action_plan_reinspect');
      const checked = plan(before, [{selector: action.selector, label: action.label, value: action.value, source: action.source}]);
      const authorized = checked.actions.find(a => a.selector === action.selector);
      if (!authorized || authorized.method !== action.method) throw Error('unsupported_or_protected_action');
      return {action, field, expected: action.method === 'selectOption'
        ? field.options.find(o => o.label === action.value).value : action.value};
    });
    // Native radios are selected by clicking the desired member; they cannot
    // be unchecked individually. Validate the whole sourced choice before any
    // write, and verify both the selected member and its deselected peers below.
    for (const {field, action} of validated.filter(e => e.field.type === 'radio')) {
      const peers = before.fields.filter(f => f.type === 'radio' && f.group === field.group);
      const desired = actionPlan.actions.filter(a => peers.some(f => f.selector === a.selector) && a.value === true);
      if (!field.group || desired.length !== 1 || peers.some(f => f.value === true &&
          f.selector !== desired[0].selector && !validated.some(e => e.field.selector === f.selector && e.action.value === false)))
        throw Error('sourced_radio_group_required');
    }
    for (const attachment of attachments) {
      const fields = before.fields.filter(f => f.selector === attachment.selector && f.label === attachment.label &&
        f.type === 'file' && f.unique && !f.disabled);
      if (fields.length !== 1) throw Error('observed_upload_control_required');
    }
    for (const entry of validated) {
      const {action} = entry;
      const locator = this.tab.playwright.locator(action.selector);
      if (action.method === 'fill') {
        await write(() => locator.fill(String(action.value)));
        await write(() => locator.press('Tab')); // commit input + blur handlers
      } else if (action.method === 'selectOption') {
        await write(() => locator.selectOption({label: action.value}));
      } else if (action.method === 'setChecked') {
        if (entry.field.type === 'radio') {
          if (action.value) await write(() => locator.click());
        } else await write(() => locator.setChecked(action.value));
      } else {
        await write(() => locator.click());
        const choices = action.widget === 'epic-react-select'
          ? await read(() => this.tab.playwright.locator(action.selector).evaluate(element =>
              Array.from(element.closest('.dropdown-autocomplete').querySelectorAll('[id*="-option-"]'))
                .filter(e => e.getClientRects().length).map(e => ({
                  label: (e.querySelector('.phone-country-name')?.innerText || e.innerText).trim(),
                  selector: '#' + CSS.escape(e.id)}))))
          : (await read(() => this.tab.playwright.getByRole('option').allTextContents({}))).map(label => ({label}));
        const usCountry = action.source?.ref === 'contact.country' && action.value === 'US';
        const names = new Set(['us', 'usa', 'united states', 'united states of america']);
        const matches = choices.filter(v => usCountry
          ? names.has(v.label.trim().toLowerCase()) : v.label.trim() === action.value);
        if (matches.length !== 1) throw Error('exact_unique_option_required');
        entry.expected = matches[0].label.trim();
        const target = matches[0].selector ? this.tab.playwright.locator(matches[0].selector)
          : this.tab.playwright.getByRole('option', {name: entry.expected, exact: true});
        await write(() => target.click());
      }
    }
    for (const attachment of attachments) {
      const field = before.fields.find(f => f.selector === attachment.selector);
      const button = this.tab.playwright.locator(field.uploadSelector || attachment.selector);
      if (await read(() => button.count()) !== 1 || !await read(() => button.isEnabled()))
        throw Error('unique_upload_button_required');
      this.checkWriteReceipt(receipt);
      const [chooser] = await Promise.all([
        read(() => this.tab.playwright.waitForEvent('filechooser', {timeoutMs: 10000})),
        write(() => button.click())
      ]);
      if (attachment.files.length > 1 && !chooser.isMultiple()) throw Error('multiple_upload_not_supported');
      await write(() => chooser.setFiles(attachment.files));
    }
    const after = await snapshot();
    this.previous = after;
    if (after.url !== before.url || gate(after).blocked || after.loading || after.readyState !== 'complete')
      throw Error('page_changed_or_blocked');
    const shape = p => JSON.stringify(p.fields.map(f => [f.selector, f.label, f.group, f.type, f.unique, f.required, f.disabled, f.readOnly, f.multiple, f.options]));
    // Epic's country selector enables its initially disabled phone input. This
    // one observed dependency is permitted only as a single-control group.
    const phoneEnabled = validated.length === 1 && !attachments.length &&
      validated[0].action.widget === 'epic-react-select' && validated[0].action.source?.ref === 'contact.country' &&
      before.fields.some(f => f.label === 'Phone' && f.disabled) &&
      after.fields.some(f => f.label === 'Phone' && !f.disabled);
    const comparedAfter = phoneEnabled ? {...after, fields: after.fields.map(f => f.label === 'Phone' ? {...f, disabled:true} : f)} : after;
    if (shape(before) !== shape(comparedAfter)) throw Error('dependent_controls_changed_reinspect');
    const changed = [...actionPlan.actions, ...attachments].map(a => a.selector);
    if (formState(before, changed) !== formState(comparedAfter, changed)) throw Error('unplanned_field_change_reinspect');
    const results = validated.map(({action, expected}) => {
      const observed = after.fields.find(f => f.selector === action.selector && f.label === action.label);
      if (!observed || observed.invalid || (observed.value !== expected && observed.value !== '<redacted>'))
        throw Error('batch_values_not_verified:' + action.label);
      return {label: action.label, status: observed.value === '<redacted>' ? 'reapplied_private_value' : 'verified'};
    });
    for (const attachment of attachments) {
      const files = after.fields.find(f => f.selector === attachment.selector)?.files || [];
      const expected = attachment.files.map(f => f.split('/').pop());
      if (JSON.stringify([...files].sort()) !== JSON.stringify([...expected].sort())) throw Error('attachment_names_not_verified');
    }
    return results;
  }
  async applyTextBatch(actionPlan) {
    this.requireSavedPlan(actionPlan);
    if (!this.ready) throw Error('settled_form_required');
    if (!actionPlan.actions.length || actionPlan.actions.length > 8 || actionPlan.actions.some(a => a.method !== 'fill'))
      throw Error('bounded_text_batch_required');
    const results = await this.apply(actionPlan);
    return {verified: results.map(r => r.label), page: this.previous, metrics: {...this.lastGroupMetrics}};
  }
  async upload({selector, label, files}) {
    const receipt = await this.authorize();
    this.ready = false;
    const page = await observe(this.tab);
    const field = page.fields.find(f => f.selector === selector && f.label === label && f.type === 'file' && f.unique);
    if (!field || gate(page).blocked) throw Error('observed_upload_control_required');
    await chooseFiles(this.tab, this.tab.playwright.locator(field.uploadSelector || selector), files, () => this.checkWriteReceipt(receipt));
    const after = await observe(this.tab);
    const attached = after.fields.find(f => f.selector === selector)?.files || [];
    const expected = files.map(p => p.split('/').pop());
    if (JSON.stringify([...attached].sort()) !== JSON.stringify([...expected].sort())) throw Error('attachment_names_not_verified');
    return {files: attached, verified: true};
  }
  async preflightSubmit(observedButtonName, scopeSelector = null) {
    const root = scopeSelector ? this.tab.playwright.locator(scopeSelector) : this.tab.playwright;
    const button = root.getByRole('button', {name: observedButtonName, exact: true}).filter({visible: true});
    if (await button.count() !== 1 || !(await button.isEnabled())) throw Error('observed_submit_button_required');
    return button;
  }
  async submit(attempt, observedButtonName, scopeSelector = null) {

    // A one-shot receipt is consumed before the click. On any exception the host
    // records uncertainty. Restarting a host never asks the ledger for a replay.
    if (!attempt?.may_click_submit || attempt.click_budget !== 1 || attempt.run !== this.run ||
        attempt.slug !== this.slug || attempt.owner !== this.owner || this.usedAttempts.has(attempt.attempt_id) ||
        !Number.isFinite(Date.parse(attempt.at)) || Math.abs(Date.now() - Date.parse(attempt.at)) > 60000)
      throw Error('fresh_one_shot_attempt_required');
    // Validate the actual control before consuming the one-shot receipt.
    const button = await this.preflightSubmit(observedButtonName, scopeSelector);
    const receipt = await this.guard({event: 'consume', attempt_id: attempt.attempt_id});
    if (!receipt?.allowed || receipt.attempt_id !== attempt.attempt_id || receipt.run !== this.run ||
        receipt.slug !== this.slug || receipt.owner !== this.owner || receipt.click_budget !== 1 ||
        !Number.isFinite(Date.parse(receipt.at)) || Math.abs(Date.now() - Date.parse(receipt.at)) > 60000)
      throw Error('fresh_consumed_click_receipt_required');
    this.usedAttempts.add(attempt.attempt_id);
    await button.click();
    return {attempt_id: attempt.attempt_id, observation: await this.tab.playwright.domSnapshot()};
  }
}

// One dispatch binds an immutable expected application to one real receipt.
// No mutable REPL executor/guard closure survives an application transition.
export async function withApplicationGate(tab, identity, receipt, operation) {
  const expected = Object.freeze({...identity});
  let unused = true;
  const executor = new CodexExecutor(tab, {...expected, guard: async ({event}) => {
    if (!unused || event !== 'gate') throw Error('gate_receipt_already_consumed');
    unused = false;
    return receipt;
  }});
  await executor.authorize();
  const beforeWrite = () => executor.checkWriteReceipt(receipt);
  return operation({executor, beforeWrite});
}
