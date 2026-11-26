import test from 'node:test';
import assert from 'node:assert/strict';
import {CodexExecutor, savedPlan} from '../scripts/host_browser_helpers.mjs';

const source = {file: 'fictional-profile.json', sha256: 'fixture'};
const field = (selector, type = 'text', extra = {}) => ({selector, label: selector.slice(1),
  type, unique: true, required: true, value: '', options: [], ...extra});
function fixture(fields = [field('#name'), field('#email')]) {
  const p = {url: 'http://127.0.0.1/fixture', text: '', headings: ['Apply'], fields,
    frames: [], errors: [], readyState: 'complete', loading: false, formPresent: true};
  const calls = []; let active, upload;
  const tab = {playwright: {
    evaluate: async () => { calls.push('observe'); return structuredClone(p); },
    locator: selector => {
      const f = fields.find(f => f.selector === selector);
      return {count: async () => 1, isEnabled: async () => true,
        fill: async value => { calls.push('fill'); f.value = value; },
        press: async key => { calls.push(key); },
        pressSequentially: async () => { throw Error('keyboard fallback must not run'); },
        selectOption: async ({label}) => { calls.push('select'); f.value = f.options.find(o => o.label === label).value; },
        setChecked: async value => { calls.push('check'); f.value = value; },
        click: async () => { calls.push('open'); if (f.type === 'file') upload = f; else active = f; }
      };
    },
    getByRole: (_, options) => ({
      allTextContents: async () => { calls.push('options'); return ['Yes', 'No']; },
      click: async () => { calls.push('option'); active.value = options.name; }
    }),
    waitForEvent: async () => ({isMultiple: () => false,
      setFiles: async files => { calls.push('files'); upload.files = files.map(f => f.split('/').pop()); }})
  }};
  const ex = new CodexExecutor(tab, {run: 'r', slug: 's', owner: 'o', guard: async () => {
    calls.push('gate'); return {allowed: true, run: 'r', slug: 's', owner: 'o',
      execution_strategy: 'saved-only', at: new Date(Date.now()).toISOString()};
  }});
  ex.ready = true;
  const prepare = values => savedPlan(p, {answers: fields.filter(f => f.type !== 'file').map(f =>
    ({selector: f.selector, label: f.label, value: values?.[f.selector] ?? 'Saved', source}))});
  return {p, calls, ex, tab, prepare};
}

test('mixed independent fields and uploads authorize once and observe twice', async () => {
  const f = fixture([field('#name'), field('#country', 'select-one', {options: [{label:'US',value:'us'}]}),
    field('#available', 'combobox'), field('#resume', 'file', {required:false, files:[]})]);
  const dispatch = f.ex.prepareGroup(f.prepare({'#country':'US','#available':'Yes'}),
    {uploads:[{selector:'#resume',label:'resume',files:['/synthetic/resume.pdf']}]});
  assert.deepEqual(f.calls, []);
  assert.equal((await dispatch()).length, 3);
  assert.equal(f.calls.filter(c => c === 'gate').length, 1);
  assert.equal(f.calls.filter(c => c === 'observe').length, 2);
  assert.deepEqual(f.calls.slice(0,3), ['gate','observe','fill']);
  assert.equal(f.ex.lastGroupMetrics.writePrimitives, 7);
  assert.equal(f.ex.lastGroupMetrics.readPrimitives, 6);
  assert.equal(f.ex.ready, false);
  await assert.rejects(dispatch(), /already_dispatched/);
});

test('radio replacement clicks the sourced choice and verifies deselected peer', async () => {
  const f=fixture([field('#yes','radio',{group:'Prior employer',value:true}),field('#no','radio',{group:'Prior employer',value:false})]);
  f.tab.playwright.locator=selector=>({click:async()=>{
    f.calls.push('radio-click');for(const field of f.p.fields)field.value=field.selector===selector;
  },setChecked:async()=>{throw Error('native radio uncheck/check must not be used');}});
  await f.ex.prepareGroup(f.prepare({'#yes':false,'#no':true}))();
  assert.equal(f.calls.filter(c=>c==='radio-click').length,1);
  assert.deepEqual(f.p.fields.map(f=>f.value),[false,true]);
});

test('radio click that has no effect fails verification without another click', async () => {
  const f=fixture([field('#no','radio',{group:'Prior employer',value:false})]);
  f.tab.playwright.locator=()=>({click:async()=>{f.calls.push('radio-click');}});
  await assert.rejects(f.ex.prepareGroup(f.prepare({'#no':true}))(),/batch_values_not_verified/);
  assert.equal(f.calls.filter(c=>c==='radio-click').length,1);
});

test('segmented Workday dates produce a skip plan before any write', () => {
  const f=fixture([field('#month','spinbutton',{label:'Month'})]);
  const p=f.prepare({'#month':'09'});
  assert.equal(p.disposition,'skip');assert.deepEqual(p.actions,[]);
  assert.throws(()=>f.ex.prepareGroup(p),/saved_answers_incomplete/);
  assert.deepEqual(f.calls,[]);
});

test('309 seconds spent composing before gate does not age the new receipt', async t => {
  let now = Date.now(); t.mock.method(Date, 'now', () => now);
  const f = fixture(); const dispatch = f.ex.prepareGroup(f.prepare());
  now += 309000;
  await dispatch();
  assert.equal(Date.parse(f.ex.lastGroupMetrics.authorizationAt), now);
  assert.deepEqual(f.calls.slice(0,3), ['gate','observe','fill']);
});

test('309-second-old receipt still rejects without any browser writes', async () => {
  const f = fixture();
  f.ex.guard = async () => ({allowed:true,run:'r',slug:'s',owner:'o',at:new Date(Date.now()-309000).toISOString()});
  await assert.rejects(f.ex.prepareGroup(f.prepare())(), /fresh_matching/);
  assert.deepEqual(f.calls, []);
});

test('expiry during fill prevents even the next blur and leaves readiness false', async t => {
  let now = Date.now(); t.mock.method(Date, 'now', () => now);
  const f = fixture(); const original = f.tab.playwright.locator;
  f.tab.playwright.locator = selector => { const l=original(selector); const fill=l.fill;
    l.fill=async value=>{await fill(value);now+=60001;};return l; };
  await assert.rejects(f.ex.prepareGroup(f.prepare())(), /batch_gate_expired/);
  assert.equal(f.calls.filter(c=>c==='fill').length,1);
  assert.equal(f.calls.includes('Tab'),false);assert.equal(f.ex.ready,false);
});

test('expiry while observing custom options prevents selection', async t => {
  let now = Date.now(); t.mock.method(Date,'now',()=>now);
  const f=fixture([field('#choice','combobox')]);
  const original=f.tab.playwright.getByRole;
  f.tab.playwright.getByRole=(role,options)=>{const l=original(role,options);
    l.allTextContents=async()=>{now+=60001;return ['Saved'];};return l;};
  await assert.rejects(f.ex.prepareGroup(f.prepare())(),/batch_gate_expired/);
  assert.equal(f.calls.includes('option'),false);
});

test('expiry while waiting for chooser prevents attaching files', async t => {
  let now = Date.now(); t.mock.method(Date,'now',()=>now);
  const f=fixture([field('#resume','file',{required:false,files:[]})]);
  f.tab.playwright.waitForEvent=async()=>({isMultiple:()=>false,setFiles:async()=>{throw Error('must not upload');}});
  const original=f.tab.playwright.locator;
  f.tab.playwright.locator=s=>{const l=original(s),click=l.click;l.click=async()=>{await click();now+=60001;};return l;};
  await assert.rejects(f.ex.prepareGroup(f.prepare(),{uploads:[{selector:'#resume',label:'resume',files:['/synthetic/a.pdf']}]})(),/batch_gate_expired/);
});

test('all controls prevalidate before the first mutation', async () => {
  const f=fixture();const dispatch=f.ex.prepareGroup(f.prepare());
  f.p.fields[1].label='Different question';
  await assert.rejects(dispatch(),/stale_action_plan/);
  assert.equal(f.calls.includes('fill'),false);
});

test('required dependent controls appearing after writes fail the group audit', async () => {
  const f=fixture();const original=f.tab.playwright.locator;
  f.tab.playwright.locator=s=>{const l=original(s),press=l.press;l.press=async k=>{
    await press(k);if(s==='#email')f.p.fields.push(field('#new-required'));};return l;};
  await assert.rejects(f.ex.prepareGroup(f.prepare())(),/dependent_controls_changed/);
  assert.equal(f.ex.ready,false);
});

test('duplicate controls, unsupported and oversized groups reject before gating', async () => {
  const f=fixture();const p=f.prepare();
  assert.throws(()=>f.ex.prepareGroup({...p,actions:[p.actions[0],p.actions[0]]}),/bounded_independent/);
  assert.throws(()=>f.ex.prepareGroup({...p,actions:[{...p.actions[0],method:'evaluate'}]}),/bounded_independent/);
  const many=fixture(Array.from({length:21},(_,i)=>field('#field'+i)));
  assert.throws(()=>many.ex.prepareGroup(many.prepare()),/bounded_independent/);
  assert.deepEqual(f.calls,[]);assert.deepEqual(many.calls,[]);
});

test('prepared plan is isolated from edits after composition', async () => {
  const f=fixture();const p=f.prepare();const dispatch=f.ex.prepareGroup(p);
  p.actions[0].value='Changed';await dispatch();assert.equal(f.p.fields[0].value,'Saved');
});

test('new required question after preparation blocks all writes', async () => {
  const f=fixture();const dispatch=f.ex.prepareGroup(f.prepare());
  f.p.fields.push(field('#unknown'));
  await assert.rejects(dispatch(),/stale_action_plan/);
  assert.equal(f.calls.includes('fill'),false);
});

test('changed previously verified or optional fields invalidate the full plan', async () => {
  for (const required of [true,false]) {
    const f=fixture([field('#name'),field('#untouched','text',{required,value:required?'Saved':''})]);
    const answers=[{selector:'#name',label:'name',value:'Saved',source},
      ...(required?[{selector:'#untouched',label:'untouched',value:'Saved',source}]:[])];
    const dispatch=f.ex.prepareGroup(savedPlan(f.p,{answers}));
    f.p.fields[1].value='Unexpected';
    await assert.rejects(dispatch(),/stale_action_plan/);
    assert.equal(f.calls.includes('fill'),false);
  }
});

test('group audit rejects side effects on controls outside the action list', async () => {
  const f=fixture([field('#name'),field('#optional','text',{required:false})]);
  const p=savedPlan(f.p,{answers:[{selector:'#name',label:'name',value:'Saved',source}]});
  const original=f.tab.playwright.locator;
  f.tab.playwright.locator=s=>{const l=original(s);l.press=async()=>{f.p.fields[1].value='Unexpected autofill';};return l;};
  await assert.rejects(f.ex.prepareGroup(p)(),/unplanned_field_change/);
  assert.equal(f.ex.ready,false);
});

test('role heading changing on the same URL invalidates the prepared group', async () => {
  const f=fixture();const dispatch=f.ex.prepareGroup(f.prepare());f.p.headings=['Different role'];
  await assert.rejects(dispatch(),/stale_action_plan/);assert.equal(f.calls.includes('fill'),false);
});

test('sourced ISO US maps to the one observed equivalent country label', async () => {
  const f=fixture([field('#country','combobox')]);
  f.tab.playwright.getByRole=(_,options)=>({allTextContents:async()=>['Canada','United States'],
    click:async()=>{f.p.fields[0].value=options.name;}});
  const p=savedPlan(f.p,{answers:[{selector:'#country',label:'country',value:'US',source:{...source,ref:'contact.country'}}]});
  await f.ex.prepareGroup(p)();assert.equal(f.p.fields[0].value,'United States');
});

test('country equivalences require the semantic source and one unique choice', async () => {
  for (const [ref,choices] of [['contact.country',['US','United States']],['other.question',['United States']],['contact.country',['Canada']]]) {
    const f=fixture([field('#country','combobox')]);let clicks=0;
    f.tab.playwright.getByRole=()=>({allTextContents:async()=>choices,click:async()=>{clicks++;}});
    const p=savedPlan(f.p,{answers:[{selector:'#country',label:'country',value:'US',source:{...source,ref}}]});
    await assert.rejects(f.ex.prepareGroup(p)(),/exact_unique_option/);assert.equal(clicks,0);
  }
});
