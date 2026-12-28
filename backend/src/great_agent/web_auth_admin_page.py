"""Management view shared with the desktop. No credentials or account data in the markup."""
from pathlib import Path

_UI = Path(__file__).with_name("account_ui")


def render_admin_page(username: str) -> str:
    styles = (_UI / "manager.css").read_text(encoding="utf-8")
    layout = (_UI / "layout.html").read_text(encoding="utf-8")
    script = (_UI / "manager.js").read_text(encoding="utf-8").replace("export function mountAccounts", "function mountAccounts")
    layout = layout.replace("</h1>", '</h1><nav class="back"><a href="/?workspace=research">返回工作台</a>'
                            '<a href="/account">账户信息</a></nav>', 1)
    return ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>GREAT · 账户管理</title><style>' + styles + '</style></head><body>' + layout +
            '<noscript>请启用 JavaScript 以管理账户。</noscript><script>"use strict";\n' +
            script + '\n' + _TRANSPORT + '</script></body></html>')


_TRANSPORT = r"""
async function accountRequest(action, input={}) {
  const url = '/api/v1/auth/users'
  let path=url, method='GET', body
  if(action!=='users'){
    method='POST'
    const current_password=input.currentPassword
    if(action==='create'){
      body={username:input.username,password:input.password,phone:input.phone,current_password}
    }else{
      path+='/'+input.id
      if(['edit','reset','toggle'].includes(action)){
        method='PATCH'
        body={username:action==='edit'?input.username:input.previousName,
          new_password:action==='reset'?input.password:'',
          enabled:action==='toggle'?!input.previousEnabled:input.previousEnabled,
          expected_version:String(input.version),current_password}
      }else{
        path+='/'+action
        body={username:input.previousName,revision:input.revision,current_password}
        if(action==='correct')body.phone=input.phone
        if(action==='transfer')Object.assign(body,{recipient:input.recipient,authorized:input.authorized})
      }
    }
  }
  const controller=new AbortController()
  const timer=setTimeout(()=>controller.abort(),20000)
  try{
    const response=await fetch(path,{method,redirect:'error',credentials:'same-origin',cache:'no-store',
      signal:controller.signal,headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
    const result=await response.json()
    if(!response.ok){
      if(response.status===401&&result?.error?.message!=='管理员当前密码不正确。')location.replace('/login')
      throw Error(result?.error?.message||'账户操作未完成，请刷新核对。')
    }
    if(action==='users'&&Array.isArray(result.users))return result.users
    if(result.ok!==true)throw Error('未确认操作结果，请刷新核对。')
    return result
  }catch(e){
    if(e.name==='AbortError'||e instanceof TypeError||e instanceof SyntaxError)
      throw Error('未收到服务确认，请刷新账户列表核对，避免重复提交。')
    throw e
  }finally{clearTimeout(timer)}
}
mountAccounts(document,accountRequest)
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload()})
"""
