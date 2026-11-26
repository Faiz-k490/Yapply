import test from 'node:test';
import assert from 'node:assert/strict';
import {gate, inspect, plan, compact, submissionOutcome} from '../scripts/yapply_execution/routines/page.mjs';
import {CodexExecutor} from '../scripts/host_browser_helpers.mjs';
const field = (changes={}) => ({selector:'#name',label:'Full Name',type:'text',unique:true,required:true,value:'Wrong',options:[],...changes});
const page = (changes={}) => ({url:'http://fixture.test/form',text:'',headings:['Apply'],fields:[field()],frames:[],errors:[],loading:false,readyState:'complete',formPresent:true,...changes});
const source = {file:'fixture/profile.json',sha256:'fixture'};

test('already-filled but wrong values are corrected',()=>{
 const p=page(); const result=plan(p,[{selector:'#name',label:'Full Name',value:'Correct',source}]);
 assert.equal(result.actions.length,1); assert.equal(result.actions[0].value,'Correct');
});
test('CAPTCHA infrastructure is not an active challenge',()=>{
 assert.equal(gate(page({frames:[{src:'https://www.google.test/recaptcha',title:'reCAPTCHA'}]})).blocked,false);
 assert.equal(gate(page({text:'Please complete CAPTCHA verification'})).gates[0].kind,'captcha');
});
test('terms leave independent fields fillable',()=>{
 const p=page({fields:[field(),field({selector:'#terms',label:'I waive claims and consent',type:'checkbox',value:false,checked:false})]});
 assert.equal(gate(p).blocked,false);
 const result=plan(p,[{selector:'#name',label:'Full Name',value:'Correct',source},{selector:'#terms',label:'I waive claims and consent',value:true,source}]);
 assert.equal(result.actions.length,1);assert.equal(result.unresolved[0].reason,'host_terms_check');
});
test('stable empty fields and heading alone are not readiness',()=>{
 const p=page({fields:[field({value:''})]});
 assert.equal(inspect(p,p,{expectedHeading:'Apply'}).ready,false);
 assert.equal(inspect(p,p,{expectedHeading:'Apply',allowBlankForm:true}).ready,true);
 assert.equal(inspect({...p,loading:true},p,{expectedHeading:'Apply',allowBlankForm:true}).ready,false);
 assert.equal(inspect(page(),page(),{expectedHeading:'Wrong role'}).ready,false);
});
test('delayed Workday values must stabilize',()=>{
 const empty=page({fields:[field({value:''})]});
 assert.equal(inspect(page(),empty,{expectedHeading:'Apply'}).ready,false);
 assert.equal(inspect(page(),page(),{expectedHeading:'Apply'}).ready,true);
});
test('select verification compares native value with observed label',()=>{
 const p=page({fields:[field({type:'select-one',value:'US',options:[{value:'US',label:'United States'}]})]});
 assert.equal(plan(p,[{selector:'#name',label:'Full Name',value:'United States',source}]).actions.length,0);
});
test('segmented dates and credentials are never blindly filled',()=>{
 const p=page({fields:[field({type:'date'}),field({selector:'#pw',label:'Password',type:'password',credential:true})]});
 const result=plan(p,[{selector:'#name',label:'Full Name',value:'2026-10-23',source},{selector:'#pw',label:'Password',value:'secret',source}]);
 assert.equal(result.actions.length,0);assert.equal(result.unresolved[0].reason,'use_observed_calendar_control');
});
test('large observations are paginated without silently dropping fields',()=>{
 const p=page({fields:Array.from({length:30},(_,i)=>field({selector:'#n'+i}))});
 assert.equal(compact(p).totalFields,30);assert.equal(compact(p).next,8);assert.equal(compact(p,24).fields.length,6);
});
test('paused or mismatched owner cannot mutate a field',async()=>{
 const p=page();let fills=0;
 const tab={playwright:{evaluate:async()=>p,locator:()=>({fill:async()=>{fills++;}})}};
 const executor=new CodexExecutor(tab,{strategy:'legacy-assisted',run:'r',slug:'s',owner:'o',guard:async()=>({allowed:false})});
 await executor.inspect({expectedHeading:'Apply'});await executor.inspect({expectedHeading:'Apply'});
 await assert.rejects(executor.apply(plan(p,[{selector:'#name',label:'Full Name',value:'Correct',source}])),/fresh_matching/);
 assert.equal(fills,0);
});
test('stale observations cannot redirect a trusted answer',async()=>{
 let p=page();const tab={playwright:{evaluate:async()=>p}};
 const executor=new CodexExecutor(tab,{strategy:'legacy-assisted',run:'r',slug:'s',owner:'o',guard:async()=>({allowed:true,run:'r',slug:'s',owner:'o',at:new Date().toISOString()})});
 await executor.inspect({expectedHeading:'Apply'});await executor.inspect({expectedHeading:'Apply'});
 const action=plan(p,[{selector:'#name',label:'Full Name',value:'Correct',source}]);p=page({fields:[field({label:'Other Person'})]});
 await assert.rejects(executor.apply(action),/stale_action_plan/);
});
test('submission receipt replay never clicks again',async()=>{
 let clicks=0,consumes=0;
 const tab={playwright:{getByRole:()=>({filter(){return this;},count:async()=>1,isEnabled:async()=>true,click:async()=>{clicks++;}}),domSnapshot:async()=> 'Submitted'}};
 const executor=new CodexExecutor(tab,{strategy:'legacy-assisted',run:'r',slug:'s',owner:'o',guard:async ({event,attempt_id})=>{assert.equal(event,'consume');consumes++;return {allowed:true,run:'r',slug:'s',owner:'o',at:new Date().toISOString(),attempt_id,click_budget:1};}});
 const a={may_click_submit:true,click_budget:1,run:'r',slug:'s',owner:'o',attempt_id:'a',at:new Date().toISOString()};
 await executor.submit(a,'Submit');await assert.rejects(executor.submit(a,'Submit'),/one_shot/);
 assert.equal(clicks,1);assert.equal(consumes,1);
});


test('hidden pre-mounted challenge title never blocks ordinary Ashby fields',()=>{
 assert.equal(gate(page({frames:[{src:'https://captcha.test/recaptcha/bframe',title:'recaptcha challenge expires in two minutes'}]})).blocked,false);
 assert.equal(gate(page({frames:[{src:'https://captcha.test/recaptcha/bframe',title:'challenge',activeChallenge:true}]})).blocked,true);
});
test('Khan Academy exact closed-posting message is recognized',()=>{
 assert.equal(gate(page({text:'The job you are looking for is no longer open.'})).gates[0].kind,'posting_closed');
});
test('validation classification requires explicit rejection, not a remaining form',()=>{
 assert.equal(submissionOutcome(page(), 'a').outcome,'unknown');
 assert.equal(submissionOutcome(page({text:'Your form needs corrections. Missing entry for required field: Email'}),'a').outcome,'validation_rejected');
 assert.equal(submissionOutcome(page({text:'Your application was successfully submitted. Your form needs corrections. Missing entry for required field'}),'a').outcome,'confirmed');
});
test('submit preflight fails before consuming receipt when control is ambiguous',async()=>{
 let consumes=0;
 const tab={playwright:{getByRole:()=>({filter(){return this;},count:async()=>2})}};
 const ex=new CodexExecutor(tab,{strategy:'legacy-assisted',run:'r',slug:'s',owner:'o',guard:async()=>{consumes++;}});
 await assert.rejects(ex.submit({may_click_submit:true,click_budget:1,run:'r',slug:'s',owner:'o',attempt_id:'a',at:new Date().toISOString()},'Submit'),/observed_submit_button/);
 assert.equal(consumes,0);
});
test('bounded text batch audits once before and once after native writes',async()=>{
 let reads=0,guards=0;const p=page({fields:[field(),field({selector:'#email',label:'Email',value:'old'})]});
 const tab={playwright:{evaluate:async()=>{reads++;return structuredClone(p);},locator:sel=>({
 press:async key=>{if(key==='Backspace')p.fields.find(f=>f.selector===sel).value='';},
 fill:async value=>{p.fields.find(f=>f.selector===sel).value=value;}})}};
 const ex=new CodexExecutor(tab,{strategy:'legacy-assisted',run:'r',slug:'s',owner:'o',guard:async()=>{guards++;return {allowed:true,run:'r',slug:'s',owner:'o',at:new Date().toISOString()};}});
 await ex.inspect({expectedHeading:'Apply'});await ex.inspect({expectedHeading:'Apply'});reads=0;
 const result=await ex.applyTextBatch(plan(p,p.fields.map(f=>({...f,value:'Correct',source}))));
 assert.equal(reads,2);assert.equal(guards,1);assert.equal(result.verified.length,2);assert.equal(ex.ready,false);
});
test('text batch refuses unsupported controls before writing anything',async()=>{
 let writes=0;const p=page({fields:[field({type:'password',credential:true})]});
 const tab={playwright:{evaluate:async()=>p,locator:()=>({press:async()=>{writes++;}})}};
 const ex=new CodexExecutor(tab,{strategy:'legacy-assisted',run:'r',slug:'s',owner:'o',guard:async()=>({allowed:true,run:'r',slug:'s',owner:'o',at:new Date().toISOString()})});ex.ready=true;
 await assert.rejects(ex.applyTextBatch({url:p.url,actions:[{selector:'#name',label:'Full Name',before:'Wrong',value:'x',source,method:'fill'}]}),/page_changed_or_blocked|unsupported_or_protected/);
 assert.equal(writes,0);
});

test('pending autofill prevents corrections until completion and stable audit',async()=>{
 let state='Autofill running'; const p=page();
 const ex=new CodexExecutor({getAXState:async()=>state,playwright:{evaluate:async()=>p}},
 {strategy:'legacy-assisted',run:'r',slug:'s',owner:'o',guard:async()=>({})});
 ex.autofillPending=true;ex.autofillChecks=0;ex.ready=true;
 assert.equal((await ex.inspect({expectedHeading:'Apply'})).reason,'autofill_in_progress');
 await assert.rejects(ex.applyTextBatch({actions:[]}),/settled_form_required/);
 state='Autofill complete';
 assert.equal((await ex.inspect({expectedHeading:'Apply'})).ready,false);
 assert.equal((await ex.inspect({expectedHeading:'Apply'})).ready,true);
});

test('long essay batching uses native fill and blur without per-character events',async()=>{
 const p=page({fields:[field({type:'textarea',label:'Project',value:'old'})]});
 const essay='A grounded project response. '.repeat(150);let fills=0,typed=0,committed='';
 const tab={playwright:{evaluate:async()=>structuredClone(p),locator:()=>({
  fill:async value=>{fills++;p.fields[0].value=value;},
  pressSequentially:async()=>{typed++;throw Error('long answer must not type character by character');},
  press:async key=>{if(key==='Tab')committed=p.fields[0].value;}
 })}};
 const ex=new CodexExecutor(tab,{strategy:'legacy-assisted',run:'r',slug:'s',owner:'o',guard:async()=>({allowed:true,run:'r',slug:'s',owner:'o',at:new Date().toISOString()})});
 await ex.inspect({expectedHeading:'Apply'});await ex.inspect({expectedHeading:'Apply'});
 const result=await ex.applyTextBatch(plan(p,[{selector:'#name',label:'Project',value:essay,source}]));
 assert.equal(fills,1);assert.equal(typed,0);assert.equal(committed,essay);
 assert.deepEqual(result.verified,['Project']);assert.equal(ex.ready,false);
 assert.equal((await ex.inspect({expectedHeading:'Apply'})).ready,true);
});

test('multi-select chips are audited as a set and never blindly toggled',()=>{
 const p=page({fields:[field({label:'Citizenship',type:'combobox',multiple:true,selectedValues:['Pakistan'],value:'Pakistan'})]});
 assert.deepEqual(plan(p,[{selector:'#name',label:'Citizenship',value:'Pakistan',source}]).verified,['Citizenship']);
 const wrong=plan(p,[{selector:'#name',label:'Citizenship',value:'United States',source}]);
 assert.equal(wrong.actions.length,0);assert.equal(wrong.unresolved[0].reason,'multi_select_requires_observed_option_review');
 const before=page({fields:[field({type:'combobox',multiple:true,selectedValues:['Pakistan'],value:'Pakistan'})]});
 const after=page({fields:[field({type:'combobox',multiple:true,selectedValues:['Pakistan','France'],value:'Pakistan'})]});
 assert.equal(inspect(after,before,{expectedHeading:'Apply'}).ready,false);
});

test('source-tag navigation interruption permits one fresh gated autofill retry',async()=>{
 let p=page({url:'https://fixture.test/jobs/123',fields:[field({value:''})]});let clicks=0,guards=0;
 const button={filter(){return this;},count:async()=>1,isEnabled:async()=>true,innerText:async()=> 'Autofill This Page'};
 const tab={getAXState:async()=> '10 button Description: Autofill this page, ID: fill-button',
  click:async()=>{clicks++;p={...p,url:p.url+'?gh_src=Simplify'};},
  playwright:{evaluate:async()=>structuredClone(p),domSnapshot:async()=> 'Ordinary application',getByRole:()=>button}};
 const ex=new CodexExecutor(tab,{strategy:'legacy-assisted',run:'r',slug:'s',owner:'o',guard:async()=>{guards++;return {allowed:true,run:'r',slug:'s',owner:'o',at:new Date().toISOString()};}});
 await ex.simplify();
 const interrupted=await ex.inspect({expectedHeading:'Apply',allowBlankForm:true});
 assert.equal(interrupted.reason,'autofill_navigation_interrupted');assert.equal(interrupted.retryAllowed,true);assert.equal(ex.ready,false);
 tab.click=async()=>{clicks++;};
 await ex.simplify();assert.equal(clicks,2);assert.equal(guards,2);
 assert.equal((await ex.simplify()).status,'already_tried_this_page');
 assert.equal(clicks,2);
});

test('a changed requisition never releases a pending autofill as a source-tag retry',async()=>{
 const p=page({url:'https://fixture.test/jobs/999?gh_src=Simplify'});
 const button={filter(){return this;},count:async()=>1,isEnabled:async()=>true,innerText:async()=> 'Autofill This Page'};
 const tab={getAXState:async()=> '10 button Description: Autofill this page, ID: fill-button',playwright:{evaluate:async()=>p,getByRole:()=>button}};
 const ex=new CodexExecutor(tab,{strategy:'legacy-assisted',run:'r',slug:'s',owner:'o',guard:async()=>({})});
 ex.autofillPending=true;ex.autofillChecks=0;ex.autofillStartedURL='https://fixture.test/jobs/123';ex.autofillPageKey='original';
 assert.equal((await ex.inspect({expectedHeading:'Apply'})).reason,'autofill_in_progress');
 assert.equal(ex.autofillRetryKey,undefined);assert.equal(ex.ready,false);
});
