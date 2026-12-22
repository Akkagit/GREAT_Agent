"""Authentication-page contract and browser-script regression checks, with no network."""
from html.parser import HTMLParser
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from great_agent.web_auth_pages import render_page


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.inputs = []
        self.forms = []
        self.scripts = []
        self._script = False

    def handle_starttag(self, tag, attrs):
        if tag == "input":
            self.inputs.append(dict(attrs))
        if tag == "form":
            self.forms.append(dict(attrs))
        if tag == "script":
            self._script = True

    def handle_endtag(self, tag):
        if tag == "script":
            self._script = False

    def handle_data(self, data):
        if self._script:
            self.scripts.append(data)


@pytest.mark.parametrize("mode", ["login", "account"])
def test_html_escapes_username_and_never_embeds_a_password(mode):
    username = '\" onfocus=alert(1) x=\" <script>alert(2)</script>'
    parser = PageParser()
    parser.feed(render_page(mode, username))
    field = next(item for item in parser.inputs if item["name"] == "username")
    assert field["value"] == username
    assert "onfocus" not in field
    assert len(parser.scripts) == 1
    assert all("value" not in item for item in parser.inputs if item.get("type") == "password")
    assert all(item["method"] == "post" for item in parser.forms)
    if mode == "account":
        new_passwords = [item for item in parser.inputs if item["name"].startswith("new_")]
        assert len(new_passwords) == 2
        assert all("required" not in item and item["autocomplete"] == "new-password" for item in new_passwords)
        assert parser.forms[-1]["action"] == "/api/v1/auth/logout"


def test_unknown_mode_is_rejected():
    with pytest.raises(ValueError):
        render_page("<script>")


def test_only_admin_personal_page_links_to_account_management():
    assert 'href="/admin/accounts"' in render_page("account", "owner", is_admin=True)
    assert 'href="/admin/accounts"' not in render_page("account", "member")
    assert 'href="/admin/accounts"' not in render_page("login", is_admin=True)
    assert "仅此账号" in render_page("account", "member")


def test_browser_auth_flows_and_stale_logout_broadcast():
    """Run the actual rendered script in jsdom; substitute only browser/network boundaries."""
    root = Path(__file__).resolve().parents[2]
    if not shutil.which("node") or not (root / "frontend/node_modules/jsdom").is_dir():
        pytest.skip("Browser script checks require Node.js and frontend npm dependencies")
    result = subprocess.run(
        ["node", "-e", _BROWSER_CHECKS],
        input=json.dumps({"login": render_page("login"), "account": render_page("account", "owner")}),
        capture_output=True, text=True, encoding="utf-8", cwd=root, timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "browser auth checks passed" in result.stdout


_BROWSER_CHECKS = r"""
const {JSDOM}=require('./frontend/node_modules/jsdom');
const assert=require('node:assert/strict');
const pages=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
const settle=()=>new Promise(resolve=>setImmediate(resolve));
function setup(mode, healthStatus=401, fragment=''){
  const dom=new JSDOM(pages[mode],{url:'https://great.example/'+mode+fragment,runScripts:'outside-only'});
  const w=dom.window, requests=[], broadcasts=[], channels=[], navigations=[];
  w.sessionStorage.setItem('knowledge-draft:old','private');w.sessionStorage.setItem('other','keep');
  w.sessionStorage.setItem('great:library-creation:workspace:private','private selected-file manifest');
  const response={status:200,ok:true,text:async()=>JSON.stringify({ok:true})};
  w.fetch=async(url,options)=>{
    requests.push({url,options});
    return String(url).endsWith('/health')?{status:healthStatus,ok:healthStatus===200}:response;
  };
  w.BroadcastChannel=class{
    constructor(name){this.name=name;this.listeners=[];channels.push(this)}
    addEventListener(type,fn){if(type==='message')this.listeners.push(fn)}
    postMessage(data){broadcasts.push(data)}close(){}
    receive(data){this.listeners.forEach(fn=>fn({data}))}
  };
  w.setTimeout=(fn,delay)=>{if(delay<2000)queueMicrotask(fn);return 1};w.clearTimeout=()=>{};
  const script=w.document.querySelector('script').textContent;
  new w.Function('location',script)({replace:url=>navigations.push(url),origin:w.location.origin,hash:w.location.hash,search:w.location.search});
  const field=name=>w.document.getElementById(name);
  const submit=()=>field('auth-form').dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));
  return {dom,w,field,submit,requests,broadcasts,channels,navigations,response,setHealth:n=>healthStatus=n};
}
(async()=>{
  let f=setup('login');await settle();
  assert(f.broadcasts.includes('signed-out'));assert.equal(f.w.sessionStorage.getItem('knowledge-draft:old'),null);
  assert.equal(f.w.sessionStorage.getItem('great:library-creation:workspace:private'),null);
  f.field('username').value='owner';f.field('password').value='old-secret';f.submit();await settle();
  assert(f.navigations.includes('/?workspace=research'));assert.equal(f.field('password').value,'');f.dom.window.close();
  // Device pairing survives login only as a bounded allowlisted fragment.
  for(const [fragment,expected] of [
    ['?workspace=knowledge&knowledge_base=kb-3&knowledge_chat=doc-4&next=https://evil.example',
      '/?workspace=knowledge&knowledge_base=kb-3&knowledge_chat=doc-4'],
    ['?experiment=exp-1&view=run', '/?experiment=exp-1'],
    ['?workspace=research#connector_code=ABCD-2345&token=private', '/?workspace=research#connector_code=ABCD-2345'],
    ['#connector_code=ABCD-2345&next=https://evil.example&token=private', '/#connector_code=ABCD-2345'],
    ['#connector_request=12345678-1234-1234-1234-123456789abc&connector_authorization=87654321-1234-1234-1234-123456789abc',
      '/#connector_request=12345678-1234-1234-1234-123456789abc&connector_authorization=87654321-1234-1234-1234-123456789abc'],
    ['#redirect=https://evil.example&device_code=not-a-browser-secret', '/?workspace=research'],
    ['#connector_code='+encodeURIComponent('<script>bad</script>'), '/?workspace=research'],
    ['#connector_code='+('a'.repeat(101)), '/?workspace=research'],
  ]){
    f=setup('login',401,fragment);await settle();
    f.field('username').value='owner';f.field('password').value='old-secret';f.submit();await settle();
    assert.deepEqual(f.navigations,[expected]);
    assert(f.requests.every(request=>!String(request.url).includes('connector_code')&&!String(request.options.body||'').includes('ABCD-2345')));
    f.dom.window.close();
  }
  f=setup('login',200);await settle();
  assert.equal(f.broadcasts.length,0);assert.equal(f.w.sessionStorage.getItem('knowledge-draft:old'),'private');
  assert.equal(f.w.sessionStorage.getItem('great:library-creation:workspace:private'),'private selected-file manifest');f.dom.window.close();
  f=setup('account',200);f.channels[0].receive('signed-out');await settle();
  assert.equal(f.navigations.length,0);assert.equal(f.w.sessionStorage.getItem('knowledge-draft:old'),'private');
  f.setHealth(401);f.channels[0].receive('signed-out');await settle();
  assert(f.navigations.includes('/login'));assert.equal(f.w.sessionStorage.getItem('knowledge-draft:old'),null);
  assert.equal(f.w.sessionStorage.getItem('great:library-creation:workspace:private'),null);f.dom.window.close();
  f=setup('account');f.field('current_password').value='old-secret';f.field('username').value='new-owner';f.submit();await settle();
  assert.deepEqual(JSON.parse(f.requests.find(r=>r.options.method==='POST').options.body),{username:'new-owner',current_password:'old-secret',new_password:''});
  assert(f.navigations.includes('/login'));assert.equal(f.w.sessionStorage.getItem('other'),'keep');f.dom.window.close();
  f=setup('account');f.field('generate-username').click();assert.match(f.field('username').value,/^great_[a-f0-9]{12}$/);
  f.field('generate-password').click();assert.equal(f.field('new_password').value.length,20);assert.equal(f.field('new_password').value,f.field('new_password_confirm').value);
  f.w.document.querySelector('[data-toggle="new_password"]').click();assert.equal(f.field('new_password').type,'text');
  f.field('current_password').value='old-secret';f.field('new_password_confirm').value='different-secret';f.submit();await settle();assert.equal(f.requests.length,0);f.dom.window.close();
  for(const [status,body] of [[502,'<html>gateway</html>'],[200,'<html>not-json</html>'],[403,JSON.stringify({error:{message:'<img src=x onerror=alert(1)>'}})]]){
    f=setup('account');f.response.status=status;f.response.ok=status===200;f.response.text=async()=>body;
    f.field('current_password').value='old-secret';f.submit();await settle();
    assert.equal(f.navigations.length,0);assert.equal(f.field('auth-form').querySelector('button[type="submit"]').disabled,false);
    assert.equal(f.field('message').querySelector('img'),null);if(status===502)assert.match(f.field('message').textContent,/HTTP 502/);f.dom.window.close();
  }
  f=setup('account');f.response.redirected=true;f.response.url='https://great.example/login';
  f.field('logout-form').dispatchEvent(new f.w.Event('submit',{cancelable:true}));await settle();
  assert(f.navigations.includes('/login'));assert.equal(f.requests[0].options.method,'POST');assert.equal(f.requests[0].options.body,undefined);f.dom.window.close();
  console.log('browser auth checks passed');
})().catch(error=>{console.error(error);process.exitCode=1});
"""
