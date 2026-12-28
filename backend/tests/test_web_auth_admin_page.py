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


_SETUP = r"""
const {JSDOM} = require('./frontend/node_modules/jsdom')
const assert = require('node:assert/strict')
const html = JSON.parse(require('node:fs').readFileSync(0, 'utf8'))
const dom = new JSDOM(html, {url:'https://great.example/admin/accounts',runScripts:'outside-only'})
const w=dom.window, document=w.document, $=s=>document.querySelector(s)
w.HTMLDialogElement.prototype.showModal=function(){this.setAttribute('open','')}
w.HTMLDialogElement.prototype.close=function(){this.removeAttribute('open')}
const writes=[], redirects=[]
const users=Array.from({length:13},(_,i)=>({username:i?'member_'+i:'owner',role:i?'member':'admin',
  id:i+1,created_at:1700000000+i*86400,version:2,revision:'a'.repeat(64),enabled:i!==11&&i!==12,
  phone_tail:i===12?'6108':null,phone_verified:i===12,tasks:i===11?{devices:2}:{}}))
let status=200, readStatus=200
w.fetch=async(url, options)=>{
  const read=options.method==='GET'
  if(!read)writes.push({url,method:options.method,body:JSON.parse(options.body)})
  const code=read?readStatus:status
  return {status:code,ok:code<300,json:async()=>code<300?(read?{users}:{ok:true,pending:true,id:14}):
    {error:{message:code===401?'管理员当前密码不正确。':'<img src=x>'}}}
}
new w.Function('location',$('script').textContent)({replace:url=>redirects.push(url)})
const settle=()=>new Promise(resolve=>setImmediate(resolve))
const click=s=>$(s).click()
const fill=(name,value)=>{
  const el=$('#f-'+name)
  el.value=value
  el.dispatchEvent(new w.Event('input',{bubbles:true}))
}
const submit=async()=>{click('#overlay [type=submit]');await settle()}
const act=op=>click('[data-do="'+op+'"]')
const close=()=>click('#overlay [data-do=close]')
"""

_BROWSER_CHECKS = _SETUP + r"""
;(async()=>{
  await settle()
  assert.equal($('#rows tr strong').textContent,'owner')
  act('personal')
  assert.equal($('#overlay input'),null)
  close()
  act('create')
  act('generateUser')
  assert.match($('#f-username').value,/^great_[A-Za-z0-9_-]{10}$/)
  fill('username','new-member')
  act('generate')
  assert.equal($('#f-password').value.length,20)
  const generated=$('#f-password').value
  act('see')
  assert.equal($('#f-password').type,'text')
  fill('current','owner-secret')
  await submit()
  assert.match($('.feedback').textContent,/手机号/)
  fill('phone','13800000001')
  fill('repeat','different-password')
  await submit()
  assert.match($('.feedback').textContent,/不一致/)
  assert.equal(writes.length,0)
  fill('repeat',generated)
  status=401
  await submit()
  assert.equal($('#f-current').value,'')
  assert.equal(redirects.length,0)
  assert($('#overlay').open)
  status=409
  fill('current','retry')
  await submit()
  assert.equal($('img'),null)
  assert.equal($('.feedback').textContent,'<img src=x>')
  status=201
  fill('current','retry')
  await submit()
  assert.deepEqual(writes.at(-1).body,{username:'new-member',phone:'13800000001',password:generated,current_password:'retry'})
  assert(!$('#overlay').open)
  assert.equal($('#f-password'),null)
  act('delete')
  fill('current','secret')
  fill('match','owner')
  assert($('#overlay [type=submit]').disabled)
  fill('match','member_12')
  await submit()
  assert.equal(writes.at(-1).url,'/api/v1/auth/users/13/delete')
  assert.equal(writes.at(-1).body.revision,'a'.repeat(64))
  readStatus=503
  act('refresh')
  await settle()
  assert.equal($('#rows tr'),null)
  assert(!$('#problem').hidden)
})().catch(error=>{console.error(error);process.exitCode=1}).finally(()=>dom.window.close())
"""

_COMPACT_CHECKS = _SETUP + r"""
;(async()=>{
  await settle()
  assert.equal(document.querySelectorAll('#rows tr').length,10)
  click('[aria-label="下一页"]')
  assert.equal(document.querySelectorAll('#rows tr').length,3)
  const search=value=>{$('#q').value=value;$('#q').dispatchEvent(new w.Event('input'))}
  search('6108')
  assert.equal($('#rows strong').textContent,'member_12')
  assert.equal(document.querySelectorAll('#rows tr').length,1)
  search('')
  click('[data-state="待交接"]')
  assert.equal($('#rows strong').textContent,'member_11')
  assert.equal($('[data-do=delete]'),null)
  act('blocked')
  assert.match($('#overlay').textContent,/2 项/)
  act('message')
  assert(!$('.message').textContent.includes('member_11'))
  close()
  click('[data-state="待交接"]')
  search('member_10')
  act('edit')
  fill('username','renamed')
  await submit()
  assert.equal(writes.length,0)
  fill('current','owner-secret')
  await submit()
  assert.equal(writes.at(-1).method,'PATCH')
  assert.equal(writes.at(-1).body.username,'renamed')
  act('toggle')
  fill('current','owner-secret')
  await submit()
  assert.deepEqual(writes.at(-1).body,{username:'member_10',enabled:false,expected_version:'2',
    current_password:'owner-secret',new_password:''})
  act('reset')
  act('generate')
  close()
  assert.equal($('#f-current'),null)
  assert.equal(writes.length,2)
})().catch(error=>{console.error(error);process.exitCode=1}).finally(()=>dom.window.close())
"""
