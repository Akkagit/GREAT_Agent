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


def render_page(mode: str, username: str = "", *, is_admin: bool = False) -> str:
    """仅允许固定页面类型；用户名只进入经过 HTML 转义的属性值。"""
    if mode not in {"login", "account"}:
        raise ValueError("Unknown authentication page")
    account = mode == "account"
    title = "账号设置" if account else "登录 GREAT"
    intro = "修改成功后，仅此账号的已登录会话会退出，请使用新信息重新登录。" if account else "登录后继续研究与实验。"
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
    footer = (
        '<div class="footer"><a href="/?workspace=research">返回工作台</a>'
        + ('<a href="/admin/accounts">账号管理</a>' if is_admin else "")
        + '<form id="logout-form" method="post" action="/api/v1/auth/logout">'
        '<button type="submit">退出登录</button></form></div>'
    ) if account else ""
    content = (
        f'<h1>{title}</h1><p class="intro">{intro}</p>'
        f'<form id="auth-form" data-mode="{mode}" action="/api/v1/auth/{mode}" method="post">'
        f'{username_field}{fields}<button class="primary" type="submit">'
        f'{"保存修改" if account else "登录"}</button></form>'
        '<p id="message" role="status" aria-live="polite" aria-atomic="true"></p>'
        f'{footer}<noscript>请启用 JavaScript 以登录或修改账号。</noscript>'
    )
    return _render_document(content, _AUTH_SCRIPT)


def _render_document(content: str, script: str, *, title: str = "GREAT · 账号访问", styles: str = "") -> str:
    return (
        _PAGE.replace("<!--TITLE-->", title)
        .replace("/* PAGE STYLES */", styles)
        .replace("/* PAGE SCRIPT */", script)
        .replace("<!--CONTENT-->", content)
    )


_PAGE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title><!--TITLE--></title><meta name="referrer" content="same-origin">
<style>
:root{font-family:"Segoe UI Variable","Noto Sans SC","Microsoft YaHei UI",sans-serif;color:#17243b;background:#f5f7fa;font-synthesis:none}
*{box-sizing:border-box}body{margin:0;min-width:320px}main{width:min(100% - 32px,480px);margin:7vh auto;padding:30px;background:white;border:1px solid #d7dee9;border-top:4px solid #0891b2}
.brand{display:flex;gap:12px;align-items:center;margin-bottom:32px}.mark{display:grid;place-items:center;width:36px;height:36px;border-radius:50%;background:#17243b;color:white;font:600 20px Bahnschrift,sans-serif;box-shadow:inset -6px 0 #0891b2}.brand strong{font:600 19px Bahnschrift,"Segoe UI",sans-serif}
h1{font-size:26px;line-height:1.3;margin:0 0 10px}.intro{color:#647188;font-size:14px;line-height:1.7;margin:0 0 22px}
label{display:block;margin:17px 0 7px;font-size:14px}input,button{font:inherit;min-height:44px;border:1px solid #d7dee9;border-radius:4px}input{width:100%;min-width:0;padding:10px;color:#17243b;background:white}
.password{display:flex;gap:8px}.password input{flex:1}.password button{flex:none;min-width:58px}
button{padding:9px 13px;cursor:pointer;background:#f5f7fa;color:#17243b}button:hover{border-color:#1d4ed8}button:disabled{opacity:.55;cursor:wait}
.primary{width:100%;margin-top:24px;color:white;background:#1d4ed8;border-color:#1d4ed8;font-weight:600}a{color:#1d4ed8;text-underline-offset:3px}
:focus-visible{outline:3px solid #0891b2;outline-offset:3px}.hint{font-size:12px;line-height:1.6;color:#647188;margin:7px 0 0}
.generate{display:flex;align-items:center;gap:12px;margin-top:16px}.generate .hint{flex:1;margin:0}.footer{border-top:1px solid #d7dee9;padding-top:16px;display:flex;justify-content:space-between;align-items:center;font-size:14px}
#message{min-height:1.6em;font-size:14px;line-height:1.6;overflow-wrap:anywhere;color:#b42318}#message.success{color:#18794e}noscript{display:block;margin-top:16px;color:#b42318}
@media(max-width:480px){main{margin:20px auto;padding:22px}.generate{align-items:flex-start;flex-direction:column}h1{font-size:24px}}
/* PAGE STYLES */
</style></head><body><main><div class="brand"><span class="mark" aria-hidden="true">G</span><strong>GREAT</strong></div>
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

function notify(text, success = false) {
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
  notify(logout ? '正在退出…' : '正在提交…');
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 20000);
  let succeeded = false;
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
        const detail = data?.error?.message ?? data?.detail ?? data?.message;
        throw new Error(response.status === 502
          ? '网关暂时不可用（HTTP 502），请稍后重试。'
          : typeof detail === 'string' ? detail : '请求失败（HTTP ' + response.status + '），请重试。');
      }
      if (data?.ok !== true) {
        throw new Error('服务器响应格式异常，请重新登录核对操作结果。');
      }
    }
    succeeded = true;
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
      for (const key of ['connector_code', 'connector_request', 'connector_authorization']) {
        const value = incoming.get(key);
        if (value && /^[A-Za-z0-9_-]{8,100}$/.test(value)) connector.set(key, value);
      }
      location.replace(connector.size ? '/#' + connector.toString() : '/?workspace=research');
    }
  } catch (error) {
    notify(error?.name === 'AbortError'
      ? '请求超时；操作可能已经生效，请重新登录核对。'
      : error instanceof TypeError ? '连接失败，请检查网络后重试。'
        : error instanceof Error ? error.message : '连接失败，请检查网络后重试。');
  } finally {
    clearTimeout(timer);
    if (!succeeded) {
      busy = false;
      controls.forEach(control => { control.disabled = false; });
    }
  }
}

form.addEventListener('submit', event => {
  event.preventDefault();
  if (busy || !form.reportValidity()) return;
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
  void submit(form.action, payload);
});

document.getElementById('logout-form')?.addEventListener('submit', event => {
  event.preventDefault();
  void submit(event.currentTarget.action, null, true);
});
"""

