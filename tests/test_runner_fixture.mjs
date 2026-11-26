import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {JSDOM} from 'jsdom';

function fixture(mode, uploadOK = true) {
  const calls=[];
  const html=readFileSync(new URL('./fixtures/runner/application.html',import.meta.url),'utf8')
    .replaceAll('__CASE__',mode).replaceAll('__BASE__','/fictional-token');
  const dom=new JSDOM(html,{url:'http://127.0.0.1:12345/fictional-token/form/'+mode,runScripts:'dangerously',
    beforeParse(window){window.fetch=async (url,options)=>{
      calls.push({url,options});
      return {ok:uploadOK,json:async()=>({receipt:'fixture-example'})};
    };}});
  const w=dom.window, el=id=>w.document.getElementById(id);
  const event=(id,kind)=>el(id).dispatchEvent(new w.Event(kind,{bubbles:true,cancelable:true}));
  const tick=()=>new Promise(resolve=>setImmediate(resolve));
  return {dom,w,el,event,tick,calls};
}

test('fixture only submits values observed through input/change and completed uploads',async()=>{
  const f=fixture('success');
  try {
    for(const [id,value] of [['name','Jordan Example'],['essay','x'.repeat(1000)]]) {
      f.el(id).value=value; f.event(id,'input'); f.event(id,'blur');
    }
    assert.equal(f.el('state').disabled,true);
    f.el('country').value='US'; f.event('country','change');
    assert.equal(f.el('state').disabled,false);
    f.el('state').value='IL'; f.event('state','change');
    f.el('custom').click(); assert.equal(f.el('options').hidden,false);
    f.el('engineering').click(); f.el('yes').click();
    assert.equal(f.el('options').hidden,true);
    for(const id of ['resume','cover']) {f.event(id,'change'); await f.tick();}
    f.w.document.querySelector('form').dispatchEvent(new f.w.Event('submit',{cancelable:true}));
    await f.tick();
    const submission=f.calls.find(c=>c.url.includes('/submit/'));
    assert(submission);
    const body=JSON.parse(submission.options.body);
    assert.deepEqual(body.values,{name:'Jordan Example',essay:'x'.repeat(1000),country:'US',state:'IL',team:'Engineering',available:'Yes'});
    assert.equal(body.events.essayInput,1); assert.equal(body.events.blur,2);
    assert.equal(f.el('receipt').textContent,'fixture-example');
  } finally {f.dom.window.close();}
});

test('file input assignment alone and upload failure never produce a submit request',async()=>{
  const f=fixture('upload-failure',false);
  try {
    for(const id of ['resume','cover']) {f.event(id,'change'); await f.tick();}
    assert.equal(f.el('resume-status').textContent,'failed');
    f.w.document.querySelector('form').dispatchEvent(new f.w.Event('submit',{cancelable:true}));
    await f.tick();
    assert.equal(f.calls.filter(c=>c.url.includes('/submit/')).length,0);
    assert.equal(f.el('error').textContent,'Uploads incomplete');
  } finally {f.dom.window.close();}
});

test('unknown case exposes a required control with no invented answer',()=>{
  const f=fixture('unknown');
  try {
    assert.equal(f.el('unknown-label').hidden,false);
    assert.equal(f.el('unknown').required,true);
    assert.equal(f.el('unknown').value,'');
  } finally {f.dom.window.close();}
});
