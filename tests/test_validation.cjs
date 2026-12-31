const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require.resolve('../static/keep-validation.js'), 'utf8');

function fixture() {
  const events = {}, fields = [], messages = [];
  const document = {addEventListener(name, handler){events[name]=handler;}, querySelectorAll:()=>[]};
  const form = {
    matches:()=>false, querySelector:()=>null,
    querySelectorAll: selector => selector === '[data-validation-error]' ? fields.filter(f=>f.invalid) : []
  };
  function field(value='') {
    const input = {
      form, value, isConnected:true, validity:{valid:false}, validationMessage:'Enter a value.',
      matches:()=>false, closest:()=>null, setAttribute(name){if(name==='aria-invalid')this.invalid=true;},
      removeAttribute(name){if(name==='aria-invalid')this.invalid=false;},
      focus(){this.focused=true;}, scrollIntoView(){}
    };
    fields.push(input);
    return input;
  }
  vm.runInNewContext(source,{document, window:{showToast:(...args)=>messages.push(args)},
    requestAnimationFrame:callback=>callback(),queueMicrotask,URL});
  function submit(submitter) {
    const event={target:form,submitter,preventDefault(){this.prevented=true;},stopImmediatePropagation(){this.stopped=true;}};
    events.submit(event);
    return !!(event.prevented && event.stopped);
  }
  return {events,form,messages,field,submit};
}

test('native failures mark every invalid input and announce only the first', async()=>{
  const {events,messages,field}=fixture();
  const first=field(), second=field();
  for (const target of [first,second]) events.invalid({target,preventDefault(){}});
  await Promise.resolve();
  assert.deepEqual(messages,[['Enter a value.','error']]);
  assert.ok(first.focused && first.invalid && second.invalid);
  events.input({target:first});
  assert.ok(first.invalid);
  first.validity.valid=true;
  events.input({target:first});
  assert.ok(!first.invalid && second.invalid);
});

test('a password mismatch clears when either input makes the pair match',()=>{
  const {events,form,field,submit,messages}=fixture();
  const password=field('one'), confirm=field('two');
  form.querySelector=s=>({'[name="password"]':password,'[name="confirm_password"]':confirm}[s]);
  assert.ok(submit());
  assert.ok(confirm.invalid && confirm.focused && !password.invalid);
  assert.deepEqual(messages,[['Passwords must match.','error']]);
  password.value='two';events.input({target:password});
  assert.ok(!confirm.invalid && !submit());
});

test('invalid ports block saves while tests explicitly using saved settings bypass validation',()=>{
  const {events,form,field,submit}=fixture();
  const port=field('65536'), original=form.querySelectorAll;
  form.querySelectorAll=s=>s.startsWith('.connection-port')?[port]:original(s);
  assert.equal(submit({formNoValidate:true}),false);
  assert.ok(submit() && port.invalid);
  port.value='70000';events.input({target:port});assert.ok(port.invalid);
  port.value='65535';events.input({target:port});assert.ok(!port.invalid && !submit());
});

test('an empty API scope group is actionable and resets on selection',()=>{
  const {events,form,field,submit}=fixture();
  const group=field(), checkbox=field();
  checkbox.closest=s=>s==='fieldset'?group:null;
  group.matches=s=>s.startsWith('fieldset,');
  group.querySelector=()=>checkbox;
  form.querySelector=s=>s==='[name="scope"]'||(s==='[name="scope"]:checked'&&checkbox.checked)?checkbox:null;
  assert.ok(submit() && group.invalid && checkbox.focused);
  checkbox.checked=true; events.change({target:checkbox});
  assert.ok(!group.invalid && !submit());
});

test('email collections are required only for active media notifications',()=>{
  const {events,form,field,submit}=fixture();
  const group=field(), toggle=field(), eventsGroup=field();
  let media=true;
  form.matches=s=>s==='.notification-preferences';
  form.querySelector=s=>s==='.notification-events'?eventsGroup:s==='[id$="email-topics"]'?group:
    s==='[name="receive_email"]:checked'?toggle.checked:s==='[name="email_event"]:checked'?true:
    s.includes('MEDIA_ADDED')?media:null;
  assert.ok(!submit());
  toggle.checked=true;assert.ok(submit() && group.invalid);
  media=false;events.change({target:toggle});
  assert.ok(!group.invalid && !submit());
});

test('Pushover marks the event group until an event is selected or delivery is off',()=>{
  const {events,form,field,submit,messages}=fixture();
  const group=field(), first=field(), system=field(), toggle=field(), includeOwn=field();
  group.matches=s=>s.includes('div');
  group.querySelector=()=>first;
  form.matches=s=>s==='.notification-owner-preferences';
  form.querySelector=s=>({
    '#push-events':group,
    '[name="receive_pushover"]:checked':toggle.checked,
    '[name="pushover_event"]:checked':includeOwn.checked,
    '[name="pushover_event"]:checked:not([value="INCLUDE_OWN_KEEPS"])':system.checked
  })[s];
  toggle.checked=true;
  assert.ok(submit() && group.invalid && first.focused && !first.invalid);
  assert.deepEqual(messages,[['Select at least one notification event or turn off Pushover.','error']]);
  includeOwn.checked=true;events.change({target:includeOwn});
  assert.ok(group.invalid);
  system.checked=true;events.change({target:system});
  assert.ok(!group.invalid && !submit());
  system.checked=false;assert.ok(submit() && group.invalid);
  toggle.checked=false;events.change({target:toggle});
  assert.ok(!group.invalid && !submit());
});
