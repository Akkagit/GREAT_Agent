"""Run the standalone account management page in jsdom with stubbed HTTP."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest


def test_admin_page_member_management():
    from great_agent.web_auth_admin_page import render_admin_page

    root = Path(__file__).resolve().parents[2]
    if not shutil.which("node") or not (root / "frontend/node_modules/jsdom").is_dir():
        pytest.skip("Browser script checks require Node.js and frontend npm dependencies")
    result = subprocess.run(
        ["node", "-e", _BROWSER_CHECKS],
        input=json.dumps(render_admin_page("owner")),
        capture_output=True, text=True, encoding="utf-8", cwd=root, timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_compact_page_paginates_accounts_and_validates_each_form_step():
    from great_agent.web_auth_admin_page import render_admin_page

    root = Path(__file__).resolve().parents[2]
    if not shutil.which("node") or not (root / "frontend/node_modules/jsdom").is_dir():
        pytest.skip("Browser script checks require Node.js and frontend npm dependencies")
    result = subprocess.run(
        ["node", "-e", _COMPACT_CHECKS], input=json.dumps(render_admin_page("owner")),
        capture_output=True, text=True, encoding="utf-8", cwd=root, timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr


_BROWSER_CHECKS = r"""
const {JSDOM} = require('./frontend/node_modules/jsdom');
const assert = require('node:assert/strict');
const html = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const dom = new JSDOM(html, {url: 'https://great.example/admin/accounts', runScripts: 'outside-only'});
const w = dom.window;
const document = w.document;
const requests = [];
const navigations = [];
const response = (status, data) => ({status, json: async () => data});
let writeStatus = 201;
let readStatus = 200;
let healthStatus = 200;
w.fetch = async (url, options) => {
  requests.push({url, method: options.method, body: options.body});
  if (url === '/api/v1/health') return response(healthStatus, {});
  if (options.method === 'GET') return response(readStatus, {users: [
    {id: 1, username: 'owner', role: 'admin', enabled: true},
    {id: 2, username: '<img src=x>', role: 'member', enabled: false},
  ]});
  return response(writeStatus, writeStatus < 300 ? {ok: true} : {error: {message: '<img src=x>'}});
};
new w.Function('location', document.querySelector('script').textContent)({
  replace: url => navigations.push(url),
});
const id = name => document.getElementById(name);
const field = (form, name) => form.elements.namedItem(name);
const settle = () => new Promise(resolve => setImmediate(resolve));
const submit = form => form.dispatchEvent(new w.Event('submit', {cancelable: true}));
(async () => {
  await settle();
  assert.equal(id('users').querySelectorAll('button').length, 1);
  assert(id('users').querySelector('a[href="/account"]'));
  assert.equal(document.querySelector('img'), null);
  const create = id('create-form');
  const password = field(create, 'new_password');
  id('create-generate-username').click();
  assert.match(field(create, 'username').value, /^great_[a-f0-9]{12}$/);
  field(create, 'username').value = 'new-member';
  field(create, 'current_password').value = 'owner-secret';
  id('create-generate-password').click();
  assert.equal(password.value.length, 20);
  const generated = password.value;
  document.querySelector('[data-toggle="create-new_password"]').click();
  assert.equal(password.type, 'text');
  field(create, 'new_password_confirm').value = 'different-password';
  submit(create);
  assert.equal(requests.length, 1);
  field(create, 'new_password_confirm').value = generated;
  writeStatus = 401;
  submit(create);
  await settle();
  assert.equal(requests.at(-1).url, '/api/v1/health');
  assert.deepEqual(navigations, []);
  assert.equal(document.querySelector('img'), null);
  assert.match(id('message').textContent, /<img src=x>/);
  writeStatus = 201;
  submit(create);
  await settle();
  assert.deepEqual(JSON.parse(requests.at(-2).body), {username: 'new-member', password: generated, current_password: 'owner-secret'});
  assert.equal(requests.at(-1).method, 'GET');
  assert.equal(password.value, '');
  assert.equal(password.type, 'password');
  assert.equal(field(create, 'current_password').value, '');
  id('users').querySelector('button').click();
  const edit = id('edit-form');
  assert.equal(field(edit, 'enabled').checked, false);
  field(edit, 'enabled').checked = true;
  field(edit, 'username').value = 'member';
  field(edit, 'current_password').value = 'owner-secret';
  writeStatus = 200;
  submit(edit);
  await settle();
  assert.equal(requests.at(-2).method, 'PATCH');
  assert.equal(requests.at(-2).url, '/api/v1/auth/users/2');
  assert.deepEqual(JSON.parse(requests.at(-2).body), {
    username: 'member', new_password: '', enabled: true, current_password: 'owner-secret',
  });
  assert.equal(field(edit, 'current_password').value, '');
  assert.equal(edit.hidden, true);
  readStatus = 403;
  w.dispatchEvent(new w.PageTransitionEvent('pageshow', {persisted: true}));
  await settle();
  assert.equal(id('users').childElementCount, 0);
  assert(create.querySelector('button[type="submit"]').matches(':disabled'));
  assert.match(id('message').textContent, /管理/);
  readStatus = 401;
  healthStatus = 401;
  w.dispatchEvent(new w.PageTransitionEvent('pageshow', {persisted: true}));
  await settle();
  assert.equal(requests.at(-1).url, '/api/v1/health');
  assert.deepEqual(navigations, ['/login']);
})().catch(error => { console.error(error); process.exitCode = 1; }).finally(() => dom.window.close());
"""


_COMPACT_CHECKS = r"""
const {JSDOM} = require('./frontend/node_modules/jsdom');
const assert = require('node:assert/strict');
const html = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const dom = new JSDOM(html, {url:'https://great.example/admin/accounts',runScripts:'outside-only'});
const w = dom.window, d = w.document;
const id = name => d.getElementById(name);
const submit = form => form.dispatchEvent(new w.Event('submit',{cancelable:true}));
const settle = () => new Promise(resolve=>setImmediate(resolve));
w.matchMedia = () => ({matches:true,addEventListener(){}});
const accounts=Array.from({length:13},(_,i)=>({id:i+1,username:'user_'+i,role:i===0?'admin':'member',enabled:true}));
const writes=[];
w.fetch=async(url,options)=>{
 if(options.method==='GET') return {status:200,json:async()=>({users:accounts})};
 writes.push({url,method:options.method,payload:JSON.parse(options.body)});
 return {status:options.method==='POST'?201:200,json:async()=>({ok:true})};
};
new w.Function(d.querySelector('script').textContent)();
(async()=>{
 await settle();
 assert.equal(id('editor-panel').hidden,true);
 assert.equal(id('users').childElementCount,5);
 assert.equal(id('users-page').textContent,'1 / 3');
 id('users-next').click();id('users-next').click();
 assert.equal(id('users').childElementCount,3);
 assert.equal(id('users-next').disabled,true);
 id('users-prev').click();id('users-prev').click();
 assert.equal(id('users-prev').disabled,true);
 id('view-editor').click();
 const create=id('create-form');
 assert.equal(id('users-panel').hidden,true);
 submit(create);
 assert.equal(writes.length,0);
 assert.match(create.querySelector('.step-caption').textContent,/1 \/ 3/);
 id('create-username').value='new_member';
 submit(create); // Enter advances the step without issuing a network request.
 assert.match(create.querySelector('.step-caption').textContent,/2 \/ 3/);
 id('create-generate-password').click();
 id('create-new_password_confirm').value='not-the-same';
 create.querySelector('[data-next]').click();
 assert.match(id('message').textContent,/不一致/);
 assert.equal(writes.length,0);
 id('create-new_password_confirm').value=id('create-new_password').value;
 create.querySelector('[data-next]').click();
 assert.match(create.querySelector('.step-caption').textContent,/3 \/ 3/);
 submit(create);
 assert.equal(writes.length,0);
 id('create-current_password').value='admin-password';
 submit(create);await settle();
 assert.equal(writes.length,1);
 assert.equal(writes[0].payload.username,'new_member');
 assert.equal(id('create-new_password').value,'');
 assert.equal(id('create-current_password').value,'');
 assert.match(create.querySelector('.step-caption').textContent,/1 \/ 3/);
 id('view-users').click();
 id('users').querySelector('button').click();
 const edit=id('edit-form');
 assert.equal(create.hidden,true);
 assert.equal(edit.hidden,false);
 assert.equal(id('editor-panel').hidden,false);
 edit.querySelector('[data-next]').click();edit.querySelector('[data-next]').click();
 id('edit-current_password').value='admin-password';
 edit.elements.namedItem('enabled').checked=false;
 submit(edit);await settle();
 assert.equal(writes.length,2);
 assert.equal(writes[1].method,'PATCH');
 assert.equal(writes[1].payload.new_password,'');
 assert.equal(writes[1].payload.enabled,false);
 assert.equal(edit.hidden,true);
 id('view-users').click();id('users').querySelector('button').click();
 id('edit-current_password').value='unsaved-secret';
 id('edit-cancel').click();
 assert.equal(id('edit-current_password').value,'');
 assert.equal(create.hidden,false);
 assert.equal(writes.length,2);
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(()=>dom.window.close());
"""
