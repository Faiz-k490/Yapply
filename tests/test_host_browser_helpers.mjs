import test from 'node:test';
import assert from 'node:assert/strict';
import {autofillSimplify, chooseWorkdayOption, auditWorkdayContact, simplifyStatus, readSimplifyStatus, simplifySourceRedirect} from '../scripts/host_browser_helpers.mjs';

test('current running state outranks stale completion and instructional text',()=>{
 assert.equal(simplifyStatus('Autofill complete!\nAutofill running'),'pending');
 assert.equal(simplifyStatus('Keep this page open until autofill complete'),'pending');
 assert.equal(simplifyStatus('142 text Autofill complete!'),'complete');
 assert.equal(simplifyStatus('Please stay on this Workday page','Run Autofill Again'),'complete');
 assert.equal(simplifyStatus('No activity','Autofill This Page'),'idle');
});

test('visible Run Autofill Again resolves the generic accessible button label',async()=>{
 const state='42 button Description: Autofill this page, ID: fill-button';
 const button={filter(){return this;},count:async()=>1,isEnabled:async()=>true,innerText:async()=> '⚡ Run Autofill Again'};
 const tab={playwright:{getByRole:(role,options)=>{assert.equal(options.name,'Autofill this page');return button;}}};
 assert.equal(await readSimplifyStatus(tab,state),'complete');
 button.isEnabled=async()=>false;
 assert.equal(await readSimplifyStatus(tab,state),'pending');
 button.isEnabled=async()=>true;button.count=async()=>2;
 assert.equal(await readSimplifyStatus(tab,state),'pending');
});

test('only Simplify source tagging of the same exact destination permits interrupted-pass retry',()=>{
 const url='https://job-boards.greenhouse.io/example/jobs/123?pid=456';
 assert.equal(simplifySourceRedirect(url,url+'&utm_source=Simplify&gh_src=Simplify'),true);
 assert.equal(simplifySourceRedirect(url,url.replace('/123','/999')+'&gh_src=Simplify'),false);
 assert.equal(simplifySourceRedirect(url,url.replace('pid=456','pid=789')+'&gh_src=Simplify'),false);
 assert.equal(simplifySourceRedirect(url,url.replace('greenhouse.io','example.test')+'&gh_src=Simplify'),false);
 assert.equal(simplifySourceRedirect(url,url+'&source=unrelated'),false);
 assert.equal(simplifySourceRedirect(url,url),false);
});

test('binding waiver pages never trigger autofill', async () => {
  const tab = {playwright: {domSnapshot: async () => 'checkbox "I consent"\nI waive claims and indemnify the employer'},
    getAXState: async () => {throw Error('must not inspect autofill controls');}};
  assert.equal((await autofillSimplify(tab)).status, 'binding_terms_manual_fields_only');
});

test('fresh AX snapshots resolve the current autofill index after review collapse', async () => {
  const clicks = [], states = ['10 button Collapse autofill review',
    '24 button Description: Autofill this page, ID: fill-button', 'Autofill started'];
  const tab = {playwright: {domSnapshot: async () => 'ordinary profile fields'},
    getAXState: async () => states.shift(), click: async id => clicks.push(id)};
  assert.equal((await autofillSimplify(tab)).status, 'pending');
  assert.deepEqual(clicks, [10, 24]);
});

test('unsupported page is reported without speculative clicking', async () => {
  const tab = {playwright: {domSnapshot: async () => 'profile'}, getAXState: async () => 'No extension controls',
    click: async () => {throw Error('must not click');}};
  assert.equal((await autofillSimplify(tab)).status, 'unavailable');
});

test('Workday dropdown never accepts an unobserved option', async () => {
  let selected = false;
  const tab = {playwright: {getByRole: role => role === 'group'
    ? {getByRole: () => ({click: async () => {}})}
    : {evaluateAll: async () => ['Yes', 'No'], click: async () => {selected = true;}}}};
  await assert.rejects(chooseWorkdayOption(tab, 'Observed question', 'Maybe'), /Expected exact option absent/);
  assert.equal(selected, false);
});

test('stale autofill contact is corrected using trusted identity, only on observed fields', async () => {
  const values = {'Address Line 1': 'Old address', 'Postal Code': '00000'};
  const tab = {playwright: {domSnapshot: async () => '- textbox "Address Line 1"\n- textbox "Postal Code"',
    getByRole: (role, {name}) => ({evaluate: async () => values[name], fill: async value => {values[name] = value;}})}};
  const result = await auditWorkdayContact(tab, {name:'Example Candidate', email:'candidate@example.test',
    address:{street:'1 Example Street', postal_code:'12345'}});
  assert.deepEqual(result.corrected, ['Address Line 1', 'Postal Code']);
  assert.equal(values['Postal Code'], '12345');
});

test('privacy masking is never reported as evidence of a wrong answer', async () => {
  const tab = {playwright: {domSnapshot: async () => '- textbox "Email"',
    getByRole: () => ({evaluate: async () => '<redacted>', fill: async () => {}})}};
  const result = await auditWorkdayContact(tab, {name:'Example Candidate', email:'candidate@example.test'});
  assert.deepEqual(result.corrected, []);
  assert.deepEqual(result.reappliedPrivateFields, ['Email']);
});


test('upload button ambiguity never starts a dangling chooser wait',async()=>{
 const {chooseFiles}=await import('../scripts/host_browser_helpers.mjs');let waits=0;
 await assert.rejects(chooseFiles({playwright:{waitForEvent:()=>{waits++;}}},{count:async()=>2},['fixture.pdf']),/unique_upload_button/);
 assert.equal(waits,0);
});
test('upload click failure is handled together with chooser timeout',async()=>{
 const {chooseFiles}=await import('../scripts/host_browser_helpers.mjs');
 const tab={playwright:{waitForEvent:async()=>{throw Error('chooser_timeout');}}};
 await assert.rejects(chooseFiles(tab,{count:async()=>1,isEnabled:async()=>true,click:async()=>{throw Error('click_failed');}},['fixture.pdf']));
});
test('confidentiality declarations and submit-bound arbitration do not trigger autofill',async()=>{
 for(const text of ['I agree that I will not disclose confidential information', 'By clicking “Submit Application,” I confirm I have read the agreement, and I agree to the terms.']){
 const result=await autofillSimplify({playwright:{domSnapshot:async()=>text},getAXState:()=>{throw Error('must not autofill');}});
 assert.equal(result.status,'binding_terms_manual_fields_only');
 }
});
