"""GREAT 登录与账号设置页面；由 API 层为 HTML 响应设置 Cache-Control: no-store。"""
from html import escape


def _password(name: str, label: str, *, optional: bool = False) -> str:
    auto = "new-password" if name.startswith("new_") else "current-password"
    limits = ' minlength="12" maxlength="128"' if optional else ' required'
    return (
        f'<label for="{name}">{label}</label><div class="password">'
        f'<input id="{name}" name="{name}" type="password" autocomplete="{auto}"{limits}>'
        f'<button type="button" data-toggle="{name}" aria-controls="{name}" '
        f'aria-label="显示{label}" aria-pressed="false">显示</button></div>'
    )


def render_page(mode: str, username: str = "", *, is_admin: bool = False, registration_enabled: bool = False,
                sms_required: bool = False, sms_login_enabled: bool = False) -> str:
    """仅允许固定页面类型；用户名只进入经过 HTML 转义的属性值。"""
    if mode not in {"login", "account"}:
        raise ValueError("Unknown authentication page")
    account = mode == "account"
    if account and is_admin:
        return _render_document(
            f'<h1>账户信息</h1><p class="intro">{escape(username)} · 管理员</p>'
            '<div class="footer"><a href="/?workspace=research">返回工作台</a>'
            '<a href="/admin/accounts">账号管理</a>'
            '<form method="post" action="/api/v1/auth/logout"><button type="submit">退出登录</button></form></div>',
            "window.addEventListener('pageshow',e=>{if(e.persisted)location.reload()})")
    title = "账号设置" if account else "登录 GREAT"
    intro = "修改成功后，仅此账号的已登录会话会退出，请使用新信息重新登录。" if account else "登录后继续科研分析，查阅文献知识库。"
    username_field = (
        '<label for="username">用户名</label><div class="password">'
        f'<input id="username" name="username" value="{escape(username, quote=True)}" '
        'autocomplete="username" autocapitalize="none" spellcheck="false" required '
        r'pattern="[a-zA-Z0-9_.\-]{1,64}" maxlength="64" aria-describedby="username-help">'
        + ('<button type="button" id="generate-username">生成</button>' if account else "")
        + '</div><p class="hint" id="username-help">1–64 位，允许字母、数字、下划线、点和短横线。</p>'
    )
    fields = _password("current_password", "当前密码") if account else _password("password", "密码")
    if account:
        fields += (
            _password("new_password", "新密码（不修改请留空）", optional=True)
            + _password("new_password_confirm", "再次输入新密码", optional=True)
            + '<div class="generate"><button id="generate-password" type="button">生成随机密码</button>'
            '<span class="hint">12–128 位；生成器提供 20 位密码。</span></div>'
        )
    fields = username_field + fields
    switch = shortcut = ""
    if not account:
        fields = f'<fieldset id="password-fields">{fields}</fieldset>'
        if sms_login_enabled:
            fields = _LOGIN_TABS + fields
        if registration_enabled:
            # Keep the existing password-only registration form's DOM contract.
            confirm_id = "registration-confirm-fields" if sms_required or sms_login_enabled else "registration-fields"
            fields += (
                f'<fieldset id="{confirm_id}" hidden disabled>'
                + _password("new_password_confirm", "确认密码") + '</fieldset>'
            )
            switch = (
                '<div class="auth-switch"><span id="switch-text">还没有账号？</span>'
                '<button type="button" id="switch-mode">注册账号</button></div>'
            )
            if sms_required and sms_login_enabled:
                shortcut = '<button type="button" id="switch-to-sms-login" hidden>改用该手机号验证码登录</button>'
        if sms_login_enabled and not registration_enabled:
            fields += ('<fieldset id="registration-confirm-fields" hidden disabled>'
                       + _password("new_password_confirm", "确认密码") + '</fieldset>')
        if sms_login_enabled:
            switch += '<p id="activation-back" class="auth-switch" hidden><a href="/login">返回登录</a></p>'
        if sms_required or sms_login_enabled:
            fields += f'<fieldset id="sms-fields" data-register="{int(sms_required)}" hidden disabled>{_SMS_FIELDS}</fieldset>'
    footer = (
        '<div class="footer"><a href="/?workspace=research">返回工作台</a>'
        + ('<a href="/admin/accounts">账号管理</a>' if is_admin else "")
        + '<form id="logout-form" method="post" action="/api/v1/auth/logout">'
        '<button type="submit">退出登录</button></form></div>'
    ) if account else '<div class="footer"><a href="/">返回官网</a><a href="/#guide">桌面版安装指南</a></div>'
    content = (
        f'<h1>{title}</h1><p class="intro">{intro}</p>'
        f'<form id="auth-form" data-mode="{mode}" action="/api/v1/auth/{mode}" method="post">'
        f'{fields}<button class="primary" type="submit">'
        f'{"保存修改" if account else "登录"}</button></form>'
        '<p id="message" role="status" aria-live="polite" aria-atomic="true"></p>'
        f'{shortcut}{switch}{footer}<noscript>请启用 JavaScript 以登录或修改账号。</noscript>'
    )
    return _render_document(content, _AUTH_SCRIPT)


def _render_document(content: str, script: str, *, title: str = "GREAT · 账号访问", styles: str = "") -> str:
    return (
        _PAGE.replace("<!--TITLE-->", title)
        .replace("/* PAGE STYLES */", styles)
        .replace("/* PAGE SCRIPT */", script)
        .replace("<!--CONTENT-->", content)
    )


_LOGIN_TABS = """
<div id="login-tabs" role="tablist" aria-label="登录方式">
<button type="button" id="tab-password" role="tab" aria-controls="password-fields" aria-selected="true">账号密码登录</button>
<button type="button" id="tab-sms" role="tab" aria-controls="sms-fields" aria-selected="false" tabindex="-1">手机验证码登录</button>
</div>
"""


_SMS_FIELDS = r"""
<label for="phone">中国大陆手机号</label>
<div class="password"><input id="phone" name="phone" type="tel" inputmode="numeric"
 autocomplete="tel-national" placeholder="11 位手机号" maxlength="11" pattern="1[3-9][0-9]{9}" required>
<button id="send-sms" type="button">获取验证码</button></div>
<label class="sms-consent"><input type="checkbox" name="consent" required>
<span id="consent-text">同意将手机号交由阿里云发送和核验注册短信</span></label>
<details class="hint"><summary>手机号如何使用？</summary>
官网短信请求经香港网关转发。为验证登录和限制重复注册，GREAT 在账号存续期间保留号码的带密钥摘要和末四位，供验证、查重与管理员核对。
防刷记录使用号码和网络地址的摘要，在超过 32 天后随下一次发码清理。需查询或删除请联系服务管理员。</details>
<label for="code">短信验证码</label>
<input id="code" name="code" autocomplete="one-time-code" inputmode="numeric" maxlength="6"
 pattern="[0-9]{6}" placeholder="6 位数字，5 分钟内有效" required>
"""


_PAGE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title><!--TITLE--></title><meta name="referrer" content="same-origin">
<style>
:root{font-family:"Segoe UI Variable","Noto Sans SC","Microsoft YaHei UI",sans-serif;color:#211c2c;background:#f8f7fb;font-synthesis:none}
*{box-sizing:border-box}body{margin:0;min-width:320px}main{width:min(100% - 32px,480px);margin:7vh auto;padding:34px;background:white;border:1px solid #e7e4ee;border-radius:16px;box-shadow:0 12px 48px #2617350a}
.brand{display:flex;gap:10px;align-items:center;margin-bottom:32px;color:#461856}.mark{width:42px;aspect-ratio:344/304;background:url('/home/great.jpg') 42.57% 28.87% / 186.0465% auto no-repeat}.brand strong{font:650 19px "Segoe UI",sans-serif}
h1{font-size:26px;line-height:1.3;margin:0 0 10px}.intro{color:#647188;font-size:14px;line-height:1.7;margin:0 0 22px}
label{display:block;margin:17px 0 7px;font-size:14px}input,button{font:inherit;min-height:44px;border:1px solid #d7dee9;border-radius:4px}input{width:100%;min-width:0;padding:10px;color:#17243b;background:white}
.password{display:flex;gap:8px}.password input{flex:1}.password button{flex:none;min-width:58px}
button{padding:9px 13px;cursor:pointer;background:#f8f7fb;color:#4a3955}button:hover{border-color:#501e62}button:disabled{opacity:.55;cursor:wait}
.primary{width:100%;margin-top:24px;color:white;background:#501e62;border-color:#501e62;font-weight:600}a{color:#501e62;text-underline-offset:3px}
#auth-form fieldset{padding:0;margin:0;min-width:0;border:0}.auth-switch{text-align:center;margin:12px 0 18px;color:#647188;font-size:14px}
.sms-consent{display:flex;gap:7px;align-items:start;cursor:pointer;font-size:13px;line-height:1.6;margin:10px 0 0}
.sms-consent input{flex:none;width:16px;min-height:16px;margin:2px 0;accent-color:#501e62}
#sms-fields summary{cursor:pointer;color:#501e62}#send-sms{font-size:14px;color:#501e62}
#login-tabs:not([hidden]){display:flex;border-bottom:1px solid #e7e4ee}
#login-tabs button{flex:1;min-width:0;padding:8px 2px;border:0;border-bottom:3px solid transparent;border-radius:0;background:white;color:#647188;font-size:14px}
#login-tabs [aria-selected=true]{color:#501e62;border-color:#501e62;font-weight:600}
#switch-to-sms-login{width:100%;font-size:14px;color:#501e62}
main:has(#send-sms):has(#registration-confirm-fields:not([hidden])){margin-block:16px}
main:has(#send-sms):has(#registration-confirm-fields:not([hidden])) :is(.brand,.intro){margin-bottom:12px}
main:has(#send-sms):has(#registration-confirm-fields:not([hidden])) label{margin-top:11px}
#switch-mode{min-height:32px;background:none;border:0;padding:4px;color:#501e62;font-weight:600}
#switch-mode:hover{text-decoration:underline;text-underline-offset:4px}#message:empty:has(~.auth-switch){display:none}
:focus-visible{outline:2px solid #825395;outline-offset:3px}.hint{font-size:12px;line-height:1.6;color:#647188;margin:7px 0 0}
.generate{display:flex;align-items:center;gap:12px;margin-top:16px}.generate .hint{flex:1;margin:0}.footer{border-top:1px solid #d7dee9;padding-top:16px;display:flex;justify-content:space-between;align-items:center;font-size:14px}
#message{min-height:1.6em;font-size:14px;line-height:1.6;overflow-wrap:anywhere;color:#b42318}#message.success{color:#18794e}noscript{display:block;margin-top:16px;color:#b42318}
@media(max-width:480px){main{margin:20px auto;padding:22px}.generate{align-items:flex-start;flex-direction:column}h1{font-size:24px}}
/* PAGE STYLES */
</style></head><body><main><div class="brand"><span class="mark" aria-hidden="true"></span><strong>GREAT Assistant</strong></div>
<!--CONTENT-->
</main><script>
/* PAGE SCRIPT */
</script></body></html>
"""


_AUTH_SCRIPT = r"""
'use strict';
const form = document.getElementById('auth-form');
const message = document.getElementById('message');
const account = form.dataset.mode === 'account';
const field = name => form.elements.namedItem(name);
let busy = false;
let registering = false;
let smsLogin = false;
let activation = '';
function beginActivation(data, username) {
  activation = data.activation_key;
  registering = true;
  smsLogin = false;
  const pass = field('password');
  pass.value = '';
  pass.type = 'password';
  pass.autocomplete = 'new-password';
  pass.maxLength = 128;
  const reveal = document.querySelector('[data-toggle="password"]');
  reveal.textContent = '显示';
  reveal.setAttribute('aria-pressed', 'false');
  reveal.setAttribute('aria-label', '显示个人密码');
  field('username').value = username;
  field('username').readOnly = true;
  document.getElementById('login-tabs').hidden = true;
  document.getElementById('activation-back').hidden = false;
  document.getElementById('switch-mode')?.parentElement.setAttribute('hidden','');
  const confirm = document.getElementById('registration-confirm-fields');
  confirm.hidden = confirm.disabled = false;
  field('new_password_confirm').value = '';
  smsFields.hidden = smsFields.disabled = false;
  field('consent').checked = false;
  field('phone').value = '';
  document.getElementById('consent-text').textContent = '同意将手机号交由阿里云发送和核验激活短信';
  document.querySelector('h1').textContent = '激活账户';
  document.querySelector('.intro').textContent = '请输入尾号 ' + data.phone_tail + ' 的预留手机号并验证，15 分钟内完成激活。';
  document.querySelector('label[for=password]').textContent = '设置个人密码（12–128 位，不可与初始密码相同）';
  form.querySelector('.primary').textContent = '激活并登录';
  resetSms(true);
}
const smsFields = document.getElementById('sms-fields');
const shortcut = document.getElementById('switch-to-sms-login');
const usingSms = () => !!activation || smsLogin || (registering && smsFields?.dataset.register === '1');
const sendButton = document.getElementById('send-sms');
let smsId = '', nextSend = 0, countdown;
function updateSms() {
  if (!sendButton) return;
  clearTimeout(countdown);
  const wait = Math.ceil((nextSend - Date.now()) / 1000);
  sendButton.disabled = busy || wait > 0;
  sendButton.textContent = wait > 0 ? wait + ' 秒后重发' : (smsId ? '重新获取' : '获取验证码');
  if (wait > 0 && usingSms()) countdown = setTimeout(updateSms, 1000);
}
function resetSms(clearCooldown = false) {
  if (clearCooldown) nextSend = 0;
  smsId = '';
  field('code').value = '';
  notify('');
  updateSms();
}
if (sendButton) {
  field('phone').addEventListener('input', () => resetSms(true));
  field('consent').addEventListener('change', () => resetSms());
  sendButton.addEventListener('click', () => {
    if (!usingSms() || busy || nextSend > Date.now()) return;
    if (!field('phone').reportValidity() || !field('consent').reportValidity()) return;
    const url = activation ? '/api/v1/auth/activate/sms' : smsLogin ? '/api/v1/auth/login/sms/send' : '/api/v1/auth/register/sms';
    void submit(url, { phone: field('phone').value, consent: true, ...(activation ? {activation_key: activation} : {}) });
  });
}

function notify(text, success = false) {
  if (shortcut) shortcut.hidden = true;
  message.classList.toggle('success', success);
  message.textContent = text;
}

function clearPrivateDrafts() {
  try {
    Object.keys(sessionStorage)
      .filter(key => /^(knowledge-draft:|great:library-creation:|great-skill-draft:|great-agent-research-(draft|materials)-v1:)/.test(key))
      .forEach(key => sessionStorage.removeItem(key));
  } catch { /* Storage can be disabled without preventing authentication. */ }
}

function signedOut() {
  clearPrivateDrafts();
  try {
    const channel = new BroadcastChannel('great-auth');
    channel.postMessage('signed-out');
    channel.close();
  } catch { /* The server still revokes the session when channels are unavailable. */ }
}

async function sessionExpired() {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 10000);
  try {
    const response = await fetch('/api/v1/health', {
      credentials: 'same-origin', cache: 'no-store', signal: controller.signal,
    });
    return response.status === 401;
  } catch {
    return false; // A network failure is not proof that the session has ended.
  } finally {
    clearTimeout(timer);
  }
}

// A delayed login page or broadcast must not erase a newly authenticated tab's drafts.
if (!account) {
  void sessionExpired().then(expired => { if (expired && !busy) signedOut(); });
} else {
  try {
    const channel = new BroadcastChannel('great-auth');
    channel.addEventListener('message', event => {
      if (event.data !== 'signed-out') return;
      void sessionExpired().then(expired => {
        if (expired) { clearPrivateDrafts(); location.replace('/login'); }
      });
    });
  } catch { /* API responses still report an expired session. */ }
}
window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });

function randomBytes(size) {
  if (!globalThis.crypto?.getRandomValues) {
    throw new Error('浏览器无法生成安全随机内容，请手动填写。');
  }
  return crypto.getRandomValues(new Uint8Array(size));
}

document.querySelectorAll('[data-toggle]').forEach(button => {
  button.addEventListener('click', () => {
    const input = document.getElementById(button.dataset.toggle);
    const show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    button.textContent = show ? '隐藏' : '显示';
    button.setAttribute('aria-pressed', String(show));
    const label = document.querySelector('label[for="' + input.id + '"]').textContent;
    button.setAttribute('aria-label', (show ? '隐藏' : '显示') + label);
  });
});

const switchButton = document.getElementById('switch-mode');
const tabs = document.getElementById('login-tabs');
if (switchButton || tabs) {
  const passwordFields = document.getElementById('password-fields');
  const confirmFields = document.getElementById('registration-confirm-fields') || document.getElementById('registration-fields');
  const intro = document.querySelector('.intro');
  const originalIntro = intro.textContent;
  function switchMode(mode, phone = '') {
    if (busy || activation) return;
    registering = mode === 'register';
    smsLogin = mode === 'sms';
    notify('');
    form.querySelectorAll('[data-toggle][aria-pressed="true"]').forEach(button => button.click());
    const password = field('password');
    password.value = '';
    passwordFields.hidden = passwordFields.disabled = smsLogin;
    if (tabs) {
      tabs.hidden = registering;
      for (const tab of tabs.children) {
        const selected = tab.id === (smsLogin ? 'tab-sms' : 'tab-password');
        tab.setAttribute('aria-selected', String(selected));
        tab.tabIndex = selected ? 0 : -1;
      }
    }
    if (confirmFields) {
      confirmFields.hidden = confirmFields.disabled = !registering;
      field('new_password_confirm').value = '';
      password.maxLength = field('new_password_confirm').maxLength = 128;
      if (switchButton) document.getElementById('switch-text').textContent = registering ? '已有账号？' : '还没有账号？';
      if (switchButton) switchButton.textContent = registering ? '返回登录' : '注册账号';
    }
    if (smsFields) {
      smsFields.hidden = smsFields.disabled = !usingSms();
      field('phone').value = phone;
      field('consent').checked = false;
      document.getElementById('consent-text').textContent = smsLogin
        ? '同意将手机号交由阿里云发送和核验登录短信' : '同意将手机号交由阿里云发送和核验注册短信';
      resetSms(!phone);
    }
    password.autocomplete = registering ? 'new-password' : 'current-password';
    document.querySelector('h1').textContent = registering ? '注册 GREAT 账号' : '登录 GREAT';
    intro.textContent = registering ? '注册后可用同一账号登录桌面端和网页版。' : originalIntro;
    document.querySelector('label[for="password"]').textContent = registering ? '设置密码（12–128 位）' : '密码';
    document.querySelector('[data-toggle="password"]').setAttribute('aria-label', registering ? '显示设置密码' : '显示密码');
    form.querySelector('.primary').textContent = registering ? '注册并登录' : '登录';
    if (smsLogin) field(phone ? 'consent' : 'phone').focus();
    else (field('username').value ? password : field('username')).focus();
  }
  switchButton?.addEventListener('click', () => switchMode(registering ? 'password' : 'register'));
  shortcut?.addEventListener('click', () => switchMode('sms', field('phone').value));
  tabs?.addEventListener('click', event => {
    if (event.target.getAttribute('aria-selected') === 'false') {
      switchMode(event.target.id === 'tab-sms' ? 'sms' : 'password');
    }
  });
  tabs?.addEventListener('keydown', event => {
    if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
    event.preventDefault();
    switchMode(smsLogin ? 'password' : 'sms');
    tabs.querySelector('[aria-selected=true]').focus();
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && registering) switchMode('password');
  });
}

document.getElementById('generate-username')?.addEventListener('click', () => {
  try {
    const suffix = Array.from(randomBytes(6), byte => byte.toString(16).padStart(2, '0')).join('');
    field('username').value = 'great_' + suffix;
    notify('已生成用户名，保存修改后生效。', true);
  } catch (error) {
    notify(error instanceof Error ? error.message : '生成失败，请手动填写。');
  }
});

document.getElementById('generate-password')?.addEventListener('click', () => {
  try {
    // Exactly 64 symbols: six uniformly random bits per character, without modulo bias.
    const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_';
    const password = Array.from(randomBytes(20), byte => alphabet[byte & 63]).join('');
    field('new_password').value = password;
    field('new_password_confirm').value = password;
    notify('已生成 20 位随机密码，请显示并妥善保存后提交。', true);
  } catch (error) {
    notify(error instanceof Error ? error.message : '生成失败，请手动填写。');
  }
});

async function submit(url, payload, logout = false) {
  if (busy) return;
  busy = true;
  const controls = [...document.querySelectorAll('button'), ...form.querySelectorAll('input')];
  controls.forEach(control => { control.disabled = true; });
  const sending = url === '/api/v1/auth/activate/sms' || url === '/api/v1/auth/register/sms' || url === '/api/v1/auth/login/sms/send';
  notify(sending ? '正在发送验证码…' : logout ? '正在退出…' : '正在提交…');
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 20000);
  let succeeded = false;
  let focusCode = false;
  let offerLogin = false;
  try {
    const response = await fetch(url, {
      method: 'POST', credentials: 'same-origin', signal: controller.signal,
      redirect: logout ? 'follow' : 'error',
      ...(logout ? {} : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) }),
    });
    if (logout) {
      const destination = new URL(response.url);
      if (!response.ok || !response.redirected ||
          destination.origin !== location.origin || destination.pathname !== '/login') {
        throw new Error('退出失败（HTTP ' + response.status + '），请重试。');
      }
    } else {
      const raw = await response.text();
      let data = null;
      try { data = JSON.parse(raw); } catch { /* A proxy may return an HTML error page. */ }
      if (!response.ok) {
        let detail = data?.error?.message ?? data?.detail ?? data?.message;
        if (sending && response.status === 429) {
          // The server refused the resend before replacing the previous challenge.
          const seconds = data?.error?.retry_after;
          if (Number.isInteger(seconds) && seconds > 0 && seconds <= 60) nextSend = Date.now() + seconds * 1000;
          if (smsId && typeof detail === 'string') detail += ' 仍可使用有效期内的原验证码。';
        } else if (usingSms()) {
          const code = data?.error?.code;
          if (['SMS_EXPIRED', 'PHONE_BOUND', 'PHONE_NOT_BOUND', 'ACCOUNT_DISABLED'].includes(code)) resetSms();
          if (code === 'PHONE_BOUND' && registering && shortcut) {
            detail = '该手机号已绑定账号，请使用原账号登录，或直接改用手机验证码登录。';
            offerLogin = true;
          }
          if (code === 'SMS_INVALID') {
            field('code').value = '';
            focusCode = true;
          }
        }
        throw new Error(response.status === 502
          ? '网关暂时不可用（HTTP 502），请稍后重试。'
          : typeof detail === 'string' ? detail : '请求失败（HTTP ' + response.status + '），请重试。');
      }
      if (response.status === 202 && !account && !registering && !smsLogin && !sending &&
          data?.activation_required && /^[A-Za-z0-9_-]{43}$/.test(data.activation_key) && /^\d{4}$/.test(data.phone_tail)) {
        beginActivation(data, payload.username);
        return;
      }
      if (data?.ok !== true) {
        throw new Error('服务器响应格式异常，请重新登录核对操作结果。');
      }
      if (sending) {
        if (typeof data.sms_id !== 'string' || !/^[0-9a-f]{32}$/.test(data.sms_id)) {
          throw new Error('未能确认发送结果，请稍后重新获取。');
        }
        field('code').value = '';
        smsId = data.sms_id;
        focusCode = true;
        nextSend = Date.now() + 60000;
        notify('验证码已发送，5 分钟内有效。', true);
        return;
      }
    }
    succeeded = true;
    if (sendButton) {
      clearTimeout(countdown);
      field('phone').value = field('code').value = smsId = '';
      field('consent').checked = false;
    }
    form.querySelectorAll('input[autocomplete$="password"]').forEach(input => { input.value = ''; });
    if (logout || account) {
      signedOut();
      notify(logout ? '已退出，正在返回登录页。' : '已保存修改，旧会话已失效，即将重新登录。', true);
      setTimeout(() => location.replace('/login'), logout ? 0 : 1200);
    } else {
      clearPrivateDrafts();
      // A connector short code stays in the fragment, never in a server log.
      // Copy only recognized bounded fields; no arbitrary redirect URL.
      const incoming = new URLSearchParams(location.hash.slice(1));
      const connector = new URLSearchParams();
      for (const key of ['connector_code', 'connector_request', 'connector_authorization', 'authorization_id']) {
        const value = incoming.get(key);
        if (value && /^[A-Za-z0-9_-]{8,100}$/.test(value)) connector.set(key, value);
      }
      const source = new URLSearchParams(location.search);
      const target = new URLSearchParams();
      for (const key of ['workspace', 'research_session', 'knowledge_base', 'knowledge_chat',
                         'experiment', 'configuration', 'admin', 'connector_request',
                         'connector_authorization', 'authorization_id', 'request_id']) {
        const value = source.get(key);
        if (value && /^[a-zA-Z0-9_-]{1,128}$/.test(value)) target.set(key, value);
      }
      const destination = target.size ? '/?' + target : (connector.size ? '/' : '/?workspace=research');
      location.replace(destination + (connector.size ? '#' + connector : ''));
    }
  } catch (error) {
    notify(error?.name === 'AbortError'
      ? (sending ? '发送结果未知，请等一分钟后再试。' : '请求超时，操作可能已生效，请重新登录核对。')
      : error instanceof TypeError ? '连接失败，请检查网络后重试。'
        : error instanceof Error ? error.message : '连接失败，请检查网络后重试。');
  } finally {
    clearTimeout(timer);
    if (!succeeded) {
      busy = false;
      controls.forEach(control => { control.disabled = false; });
      updateSms();
      if (offerLogin) shortcut.hidden = false;
      if (focusCode) field('code').focus();
    }
  }
}

form.addEventListener('submit', event => {
  event.preventDefault();
  if (busy || !form.reportValidity()) return;
  let challenge;
  if (usingSms()) {
    if (!smsId) { notify('请先获取短信验证码。'); sendButton.focus(); return; }
    challenge = {phone: field('phone').value, code: field('code').value, sms_id: smsId};
    if (smsLogin) {
      void submit('/api/v1/auth/login/sms', challenge);
      return;
    }
  }
  const username = field('username').value;
  if (!/^[a-zA-Z0-9_.-]{1,64}$/.test(username)) {
    notify('用户名仅允许 1–64 位字母、数字、下划线、点或短横线。');
    return;
  }
  let payload = { username, password: field('password')?.value };
  if (account) {
    const next = field('new_password').value;
    if (next !== field('new_password_confirm').value) {
      notify('两次输入的新密码不一致。');
      return;
    }
    if (next && (next.length < 12 || next.length > 128)) {
      notify('新密码长度须为 12–128 位。');
      return;
    }
    payload = { username, current_password: field('current_password').value, new_password: next };
  }
  if (registering) {
    const length = Array.from(payload.password).length;
    if (length < 12 || length > 128) {
      notify('密码长度须为 12–128 位。');
      field('password').focus();
      return;
    }
    if (payload.password !== field('new_password_confirm').value) {
      notify('两次输入的密码不一致，请重新确认。');
      field('new_password_confirm').focus();
      return;
    }
    if (challenge) Object.assign(payload, challenge);
  }
  if (activation) {
    void submit('/api/v1/auth/activate', {...challenge, activation_key:activation, password:payload.password});
    return;
  }
  void submit(registering ? '/api/v1/auth/register' : form.action, payload);
});

document.getElementById('logout-form')?.addEventListener('submit', event => {
  event.preventDefault();
  void submit(event.currentTarget.action, null, true);
});
"""

