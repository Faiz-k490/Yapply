import test from 'node:test';
import assert from 'node:assert/strict';
import {CodexExecutor, savedPlan} from '../scripts/host_browser_helpers.mjs';
const field=(changes={})=>({selector:'#name',label:'Full Name',type:'text',unique:true,required:true,value:'',options:[],...changes});
const page=(fields=[field()])=>({url:'https://fixture.test/1',text:'',headings:['Apply'],fields,frames:[],errors:[],loading:false,readyState:'complete',formPresent:true});
const answer={selector:'#name',label:'Full Name',value:'Saved Candidate',source:{file:'fixture.json',sha256:'fixture'}};
const options={run:'r',slug:'s',owner:'o',guard:async()=>({allowed:true,run:'r',slug:'s',owner:'o',execution_strategy:'saved-only',at:new Date().toISOString()})};

test('default executor never opens Simplify',async()=>{
 const ex=new CodexExecutor({},options);
 assert.equal((await ex.simplify()).status,'disabled_use_saved_answers');
});
test('missing required answer prevents all partial writes',async()=>{
 const p=page([field(),field({selector:'#other',label:'Unknown required'})]);
 const plan=savedPlan(p,{answers:[answer]});
 assert.equal(plan.disposition,'skip');assert.equal(plan.actions.length,0);
 const ex=new CodexExecutor({},options);ex.ready=true;
 await assert.rejects(ex.applyTextBatch(plan),/block_and_move_on/);
});
test('optional unknown remains blank while saved values fill',async()=>{
 const p=page([field(),field({selector:'#optional',label:'Optional detail',required:false})]);
 let writes=0;
 const tab={playwright:{evaluate:async()=>structuredClone(p),locator:selector=>({
  press:async()=>{},fill:async value=>{writes++;p.fields.find(f=>f.selector===selector).value=value;}
 })}};
 const ex=new CodexExecutor(tab,options);
 await ex.inspect({expectedHeading:'Apply',allowBlankForm:true});await ex.inspect({expectedHeading:'Apply',allowBlankForm:true});
 const plan=savedPlan(p,{answers:[answer],skipped_optional:['Optional detail']});
 assert.equal(plan.disposition,'fill');
 const result=await ex.applyTextBatch(plan);
 assert.deepEqual(result.verified,['Full Name']);assert.equal(writes,1);assert.equal(p.fields[1].value,'');
});
test('unsupported required widgets park before text entry',()=>{
 const p=page([field({type:'spinbutton'})]);
 assert.equal(savedPlan(p,{answers:[answer]}).disposition,'skip');
});
test('login and unknown prefilled optional values park',()=>{
 const login=page([field({type:'password',credential:true})]);
 assert.equal(savedPlan(login,{answers:[]}).disposition,'skip');
 const p=page([field({required:false,value:'Unverified'})]);
 assert.equal(savedPlan(p,{answers:[]}).disposition,'skip');
});
test('legacy executor cannot use a saved-only workspace gate',async()=>{
 const ex=new CodexExecutor({}, {...options,strategy:'legacy-assisted'});
 await assert.rejects(ex.authorize(),/workspace_requires_saved_only/);
});
