import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {JSDOM} from 'jsdom';
import {readPageDOM, savedPlan} from '../scripts/yapply_execution/routines/page.mjs';
import {withApplicationGate, CodexExecutor} from '../scripts/host_browser_helpers.mjs';

function dom(html, url) {
  const d = new JSDOM(html, {url, runScripts:'outside-only'});
  d.window.CSS = {escape: s => s.replace(/[^a-zA-Z0-9_-]/g, c => '\\'+c)};
  d.window.HTMLElement.prototype.getClientRects = function () {
    for(let p=this;p;p=p.parentElement) if(p.hasAttribute('hidden') || p.classList.contains('hidden') || p.style.display === 'none') return [];
    return [{width:100,height:20}];
  };
  Object.defineProperty(d.window.HTMLElement.prototype,'innerText',{get(){return this.textContent;}});
  return {window:d.window, read:()=>JSON.parse(JSON.stringify(d.window.eval('('+readPageDOM.toString()+')()')))};
}
test('captured Epic DOM resolves labels, required flags, radios and upload proxies',()=>{
  const d=dom(readFileSync(new URL('./fixtures/executor/epic-rendered.html',import.meta.url),'utf8'),'https://www.epicgames.com/site/careers/jobs/6173862004');
  const p=d.read();
  assert.equal(p.fields.length,47);
  assert(p.fields.every(f=>f.label&&f.unique));
  assert(p.fields.find(f=>f.label==='First Name').required);
  assert.equal(p.fields.find(f=>f.label==='Preferred First Name').required,false);
  assert.equal(p.fields.find(f=>f.label==='Country').type,'combobox');
  const files=p.fields.filter(f=>f.type==='file');assert.equal(files.length,2);
  assert(files.every(f=>d.window.document.querySelectorAll(f.uploadSelector).length===1));
  assert.equal(p.fields.filter(f=>f.group==='Gender Identity').length,5);
});
test('nested SmartRecruiters shadow fields remain individually addressable and required',()=>{
  const d=dom('<div data-test="personal-information"><spl-input id="first-name-input"></spl-input><spl-wrapper></spl-wrapper></div>', 'https://jobs.smartrecruiters.com/oneclick-ui/company/LinkedIn3/publication/example');
  d.window.document.querySelector('spl-input').attachShadow({mode:'open'}).innerHTML='<label for="first-name-input">First name*</label><input id="first-name-input" aria-required="true">';
  const root=d.window.document.querySelector('spl-wrapper').attachShadow({mode:'open'});root.innerHTML='<spl-input></spl-input>';
  root.querySelector('spl-input').attachShadow({mode:'open'}).innerHTML='<label for="email">Email</label><input id="email" type="email" aria-required="true">';
  const p=d.read();assert(p.formPresent);assert.equal(p.fields.length,2);
  assert.deepEqual(p.fields.map(f=>[f.label,f.required,f.unique]),[['First name',true,true],['Email',true,true]]);
  assert.equal(p.fields[0].selector,'input#first-name-input');
});
test('shadow password value is never exposed and duplicate control IDs fail closed',()=>{
  const d=dom('<spl-input></spl-input><spl-wrapper></spl-wrapper>','https://jobs.smartrecruiters.com/');
  for(const host of d.window.document.querySelectorAll('spl-input,spl-wrapper'))host.attachShadow({mode:'open'}).innerHTML='<input id="pw" type="password" value="must-not-leak">';
  const p=d.read();assert(p.fields.every(f=>!f.unique&&f.value==='<credential>'&&f.credentialPresent));
  assert(!JSON.stringify(p).includes('must-not-leak'));
});
test('immutable per-dispatch identity rejects previous role receipt before operation',async()=>{
  let writes=0;const receipt={allowed:true,run:'r',slug:'old',owner:'o',at:new Date().toISOString()};
  await assert.rejects(withApplicationGate({}, {run:'r',slug:'new',owner:'o'},receipt,()=>writes++),/fresh_matching/);
  assert.equal(writes,0);
  await withApplicationGate({}, {run:'r',slug:'old',owner:'o'},receipt,({beforeWrite})=>{beforeWrite();writes++;});
  assert.equal(writes,1);
});
test('hidden upload uses its observed visible proxy and verifies filename',async()=>{
  const field={selector:'input[name="file.resume"]',label:'Resume/CV',type:'file',unique:true,uploadSelector:'.resume button',files:[],value:'',options:[]};
  const p={url:'https://www.epicgames.com/job',headings:['Apply'],text:'',fields:[field],frames:[],errors:[],formPresent:true,readyState:'complete'};
  const clicked=[];const tab={playwright:{evaluate:async()=>structuredClone(p),locator:s=>({count:async()=>1,isEnabled:async()=>true,click:async()=>clicked.push(s)}),waitForEvent:async()=>({isMultiple:()=>false,setFiles:async()=>{field.files=['resume.pdf'];}})}};
  const ex=new CodexExecutor(tab,{run:'r',slug:'s',owner:'o',guard:async()=>({allowed:true,run:'r',slug:'s',owner:'o',at:new Date().toISOString()})});
  await ex.upload({selector:field.selector,label:field.label,files:['/tmp/resume.pdf']});assert.deepEqual(clicked,['.resume button']);
});
