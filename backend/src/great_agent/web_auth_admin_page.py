"""GREAT 管理员账号页面，由 API 层验证权限并设置 no-store。"""
from html import escape

from great_agent.web_auth_pages import _render_document


def _password(prefix: str, name: str, label: str, *, required: bool = True) -> str:
    field_id = f"{prefix}-{name}"
    autocomplete = "current-password" if name == "current_password" else "new-password"
    return (
        f'<label for="{field_id}">{label}</label><div class="password">'
        f'<input id="{field_id}" name="{name}" type="password" autocomplete="{autocomplete}"'
        f' maxlength="128"{" required" if required else ""}>'
        f'<button type="button" data-toggle="{field_id}" aria-controls="{field_id}" '
        f'aria-pressed="false" aria-label="显示{label}">显示</button></div>'
    )


def _member_form(*, edit: bool) -> str:
    prefix = "edit" if edit else "create"
    label = "新密码（留空保留原密码）" if edit else "初始密码"
    username_generator = "" if edit else '<button type="button" id="create-generate-username">生成</button>'
    enabled = (
        '<div class="form-field full" data-step="2">'
        '<label class="check"><input type="checkbox" name="enabled">允许此成员登录</label>'
        '<p class="hint">修改用户名、密码或启用状态后，仅此成员的现有会话会失效。</p>'
        '</div>'
    ) if edit else ""
    return (
        f'<form id="{prefix}-form" method="post" autocomplete="off" novalidate{" hidden" if edit else ""}>'
        f'<fieldset disabled><legend>{"编辑成员" if edit else "创建成员"}</legend>'
        '<p class="step-caption" aria-live="polite"></p><div class="form-fields">'
        '<div class="form-field full" data-step="0">'
        f'<label for="{prefix}-username">用户名</label><div class="password">'
        f'<input id="{prefix}-username" name="username" autocomplete="off" required maxlength="64" '
        'autocapitalize="none" spellcheck="false">'
        f'{username_generator}</div><p class="hint">1–64 位字母、数字、下划线、点或短横线。</p></div>'
        f'<div class="form-field" data-step="1">{_password(prefix, "new_password", label, required=not edit)}</div>'
        f'<div class="form-field" data-step="1">{_password(prefix, "new_password_confirm", "再次输入密码", required=not edit)}</div>'
        f'<div class="generate full" data-step="1"><button type="button" id="{prefix}-generate-password">生成随机密码</button>'
        '<span class="hint">12–128 位，随机生成 20 位。</span></div>'
        f'{enabled}<div class="form-field full" data-step="2">{_password(prefix, "current_password", "管理员当前密码")}</div>'
        '</div><div class="form-actions">'
        + ('<button type="button" id="edit-cancel">取消编辑</button>' if edit else '')
        + '<button type="button" data-back hidden>上一步</button><button class="primary" type="button" data-next hidden>下一步</button>'
        f'<button class="primary" type="submit">{"保存成员" if edit else "创建成员"}</button>'
        '</div></fieldset></form>'
    )


def render_admin_page(username: str) -> str:
    content = (
        '<h1>账号管理</h1>'
        f'<p class="intro">管理员 <span class="owner-name" title="{escape(username, quote=True)}">{escape(username)}</span> · 所有启用的账号共享资料，均可上传文件。</p>'
        '<div class="view-tabs" id="view-tabs" role="tablist" aria-label="账号管理视图">'
        '<button id="view-users" type="button" role="tab" aria-controls="users-panel" aria-selected="true">账号列表</button>'
        '<button id="view-editor" type="button" role="tab" aria-controls="editor-panel" aria-selected="false">新建成员</button></div>'
        '<p id="message" role="status" aria-live="polite" aria-atomic="true"></p>'
        '<div class="management"><section class="users-panel" id="users-panel" aria-labelledby="users-heading">'
        '<div class="list-heading"><h2 id="users-heading">账号列表</h2><span id="user-count" class="hint"></span></div>'
        '<ul id="users"></ul><nav id="users-pagination" aria-label="账号列表分页">'
        '<button id="users-prev" type="button" disabled>上一页</button>'
        '<span id="users-page" aria-live="polite"></span>'
        '<button id="users-next" type="button" disabled>下一页</button></nav></section>'
        f'<section id="editor-panel" aria-label="成员表单">{_member_form(edit=True)}{_member_form(edit=False)}</section></div>'
        '<nav class="footer" aria-label="账号导航"><a href="/?workspace=research">返回工作台</a>'
        '<a href="/account">个人账号设置</a></nav>'
        '<noscript>请启用 JavaScript 以管理账号。</noscript>'
    )
    return _render_document(content, _SCRIPT, title="GREAT · 账号管理", styles=_STYLES)


_STYLES = """
:root{--account-row-height:76px}
html,body{height:100%;overflow:hidden}body{min-width:0}
[hidden]{display:none!important}
main{position:relative;display:flex;flex-direction:column;gap:0;width:min(100% - 32px,1440px);height:calc(100dvh - 32px);margin:16px auto;padding:clamp(16px,2.2vw,28px);min-height:0}
.brand{position:absolute;right:clamp(16px,2.2vw,28px);top:22px;margin:0;gap:8px}.brand .mark{width:30px;height:30px;font-size:18px}.brand strong{font-size:16px}
h1{font-size:clamp(22px,2vw,28px);margin:0 120px 6px 0;flex:none}
.intro{font-size:13px;line-height:1.6;margin:0 0 16px;flex:none;display:flex;align-items:baseline;flex-wrap:wrap;gap:0 4px}
.owner-name{max-width:min(38vw,320px);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;display:inline-block}
#message{flex:none;min-height:0;margin:0 0 10px;font-size:13px;line-height:1.5}#message:empty{display:none}
.management{display:grid;grid-template-columns:minmax(240px,.8fr) minmax(0,1.2fr);gap:clamp(16px,2.4vw,32px);flex:1;min-height:0}
.users-panel{display:grid;grid-template-rows:auto minmax(0,1fr) auto;gap:8px;min-height:0;min-width:0}
.list-heading{display:flex;align-items:center;justify-content:space-between;gap:8px;min-height:28px}
h2,legend{font-size:18px;font-weight:600;margin:0}.list-heading .hint{margin:0}
#users{list-style:none;padding:0;margin:0;min-height:0;overflow:hidden}
#users li{height:var(--account-row-height);display:flex;align-items:center;justify-content:space-between;gap:12px;padding:8px 0;border-bottom:1px solid #d7dee9}
#users li>div{min-width:0}#users strong{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:14px}
#users small{display:block;color:#647188;margin-top:5px;font-size:12px}#users button,#users a{flex:none}
#users-pagination{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:12px}
#users-pagination button{min-height:36px;padding:6px 10px;font-size:12px}
#editor-panel{min-width:0;min-height:0;display:flex;flex-direction:column}
#editor-panel form{display:flex;flex-direction:column;flex:1;min-height:0}
fieldset{display:flex;flex-direction:column;gap:16px;border:1px solid #d7dee9;margin:0;padding:12px 18px 16px;min-width:0;min-height:0;flex:1}
legend{padding:0 6px}.form-fields{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;align-content:start}
.form-field{min-width:0}.full{grid-column:1/-1}.form-field label{margin:0 0 6px;font-size:13px;line-height:18px}
.form-field input{padding:8px;font-size:14px}.password{gap:6px}.password button{min-width:48px;padding:8px;font-size:12px}
.hint{font-size:12px;line-height:1.5;margin-top:5px}.generate{margin:0;gap:10px;flex-direction:row;align-items:center;flex-wrap:wrap}
.generate button{font-size:12px;min-height:38px;padding:7px 10px}.generate .hint{flex:initial;margin:0}
.check{display:flex;gap:8px;align-items:center}.check input{width:18px;min-height:18px;margin:0}
.form-actions{display:flex;gap:8px;margin-top:auto;flex:none}.form-actions button{font-size:13px}.form-actions .primary{width:auto;flex:1;margin:0}
.step-caption{font-size:12px;color:#647188;line-height:18px;margin:0}.step-caption:empty{display:none}
.footer{margin-top:14px;padding-top:10px;font-size:13px;min-height:32px;flex:none;gap:12px}
.view-tabs{display:none;flex:none;gap:4px;margin:0 0 10px;padding:3px;background:#eef2f7;border-radius:5px}
.view-tabs button{flex:1;min-height:34px;padding:5px 10px;border:0;background:transparent;font-size:13px}
.view-tabs button[aria-selected=true]{background:white;box-shadow:0 1px 3px #17243b14;color:#1d4ed8}
@media(max-width:800px){.view-tabs{display:flex}.management{grid-template-columns:minmax(0,1fr)}.intro{margin-bottom:10px}}
@media(max-width:600px),(max-height:740px){
 :root{--account-row-height:64px}
 main{width:calc(100% - 24px);height:calc(100dvh - 24px);margin:12px auto;padding:14px}
 .brand{top:14px;right:14px}.brand .mark{width:26px;height:26px;font-size:16px}.brand strong{font-size:14px}
 h1{font-size:22px;margin-bottom:5px}.intro{font-size:12px;line-height:1.5;margin-bottom:8px}
 fieldset{padding:8px 12px 12px;gap:10px}legend,h2{font-size:16px}.form-fields{gap:10px}
 label{font-size:13px}.form-field input,button{min-height:40px}.form-field input{padding:7px}
 .form-field label{margin-bottom:4px}.form-actions button{min-height:38px;padding:7px 9px}
 .footer{margin-top:8px;padding-top:8px;font-size:12px;min-height:28px}
 #message{font-size:12px;margin-bottom:8px}#users li{gap:10px}
}
@media(max-width:600px){.form-fields{grid-template-columns:minmax(0,1fr)}.owner-name{max-width:36vw}}
@media(max-height:480px){main{margin:8px auto;height:calc(100dvh - 16px);padding:10px 14px}.brand{top:10px}h1{font-size:20px;margin-bottom:2px}.intro{margin-bottom:6px}.footer{margin-top:6px;padding-top:6px}fieldset{gap:6px;padding:4px 10px 8px}.form-fields{gap:6px}.hint{font-size:11px}}
"""


_SCRIPT = r"""
'use strict';
const endpoint = '/api/v1/auth/users';
const byId = id => document.getElementById(id);
const create = byId('create-form');
const edit = byId('edit-form');
const users = byId('users');
const message = byId('message');
const field = (form, name) => form.elements.namedItem(name);
let selectedId = null;
let busy = false;
let available = false;
let refreshPending = false;
let accounts = [];
let pageIndex = 0;
let pageSize = 5;
let activePane = 'users';
const steps = new Map([[create, 0], [edit, 0]]);
const narrow = window.matchMedia?.('(max-width: 800px)');
const staged = window.matchMedia?.('(max-width: 600px), (max-height: 740px)');

function updateLayout() {
  byId('users-panel').hidden = Boolean(narrow?.matches && activePane !== 'users');
  byId('editor-panel').hidden = Boolean(narrow?.matches && activePane !== 'editor');
  byId('view-users').setAttribute('aria-selected', String(activePane === 'users'));
  byId('view-editor').setAttribute('aria-selected', String(activePane === 'editor'));
  byId('view-editor').textContent = selectedId === null ? '新建成员' : '编辑成员';
  for (const form of [create, edit]) {
    const step = steps.get(form);
    form.querySelectorAll('[data-step]').forEach(group => {
      group.hidden = Boolean(staged?.matches && Number(group.dataset.step) !== step);
    });
    form.querySelector('.step-caption').textContent = staged?.matches
      ? (step + 1) + ' / 3 · ' + ['账号信息', '登录密码', '安全确认'][step] : '';
    form.querySelector('[data-back]').hidden = !staged?.matches || step === 0;
    form.querySelector('[data-next]').hidden = !staged?.matches || step === 2;
    form.querySelector('[type="submit"]').hidden = Boolean(staged?.matches && step !== 2);
  }
}

function showStep(form, step) {
  steps.set(form, step);
  activePane = 'editor';
  updateLayout();
}

function validFields(form, step) {
  const inputs = [...form.querySelectorAll('input')].filter(input =>
    step === undefined || Number(input.closest('[data-step]').dataset.step) === step);
  const invalid = inputs.find(input => !input.checkValidity());
  if (invalid) {
    showStep(form, Number(invalid.closest('[data-step]').dataset.step));
    invalid.reportValidity();
    return false;
  }
  if (step === undefined || step === 0) {
    if (!/^[a-zA-Z0-9_.-]{1,64}$/.test(field(form, 'username').value)) {
      showStep(form, 0);
      notify('用户名仅允许 1–64 位字母、数字、下划线、点或短横线。');
      return false;
    }
  }
  if (step === undefined || step === 1) {
    const password = field(form, 'new_password').value;
    if (password !== field(form, 'new_password_confirm').value) {
      showStep(form, 1);
      notify('两次输入的密码不一致。');
      return false;
    }
    if (password && (Array.from(password).length < 12 || Array.from(password).length > 128)) {
      showStep(form, 1);
      notify('密码长度须为 12–128 位。');
      return false;
    }
  }
  return true;
}

function nextStep(form) {
  const step = steps.get(form);
  if (step < 2 && validFields(form, step)) {
    notify('');
    showStep(form, step + 1);
    form.querySelector('[data-step="' + (step + 1) + '"] input')?.focus({preventScroll: true});
  }
}

function notify(text, success = false) {
  message.textContent = text;
  message.classList.toggle('success', success);
}

function setBusy(value) {
  busy = value;
  document.querySelectorAll('.management fieldset, #users button, #view-tabs button').forEach(control => {
    control.disabled = busy || !available;
  });
  updatePagination();
}

function togglePassword(button, show) {
  const input = byId(button.dataset.toggle);
  const label = input.labels[0].textContent;
  input.type = show ? 'text' : 'password';
  button.textContent = show ? '隐藏' : '显示';
  button.setAttribute('aria-pressed', String(show));
  button.setAttribute('aria-label', button.textContent + label);
}

function clearSecrets(form) {
  form.querySelectorAll('[data-toggle]').forEach(button => {
    byId(button.dataset.toggle).value = '';
    togglePassword(button, false);
  });
}

function closeEditor() {
  clearSecrets(edit);
  selectedId = null;
  edit.hidden = true;
  create.hidden = false;
  steps.set(edit, 0);
  updateLayout();
}

function lockPage() {
  available = false;
  users.replaceChildren();
  accounts = [];
  byId('user-count').textContent = '';
  clearSecrets(create);
  closeEditor();
}

async function request(url, method, payload) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 20000);
  try {
    const response = await fetch(url, {
      method, credentials: 'same-origin', cache: 'no-store',
      redirect: 'error', signal: controller.signal,
      ...(payload ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)} : {}),
    });
    if (url === '/api/v1/health') return {status: response.status};
    let data;
    try {
      data = await response.json();
    } catch (error) {
      if (error?.name === 'AbortError') throw error;
    }
    return {status: response.status, data};
  } finally {
    clearTimeout(timer);
  }
}

async function failure(status, data) {
  if (status === 403) {
    lockPage();
    throw new Error('账号管理当前不可用（HTTP 403）。请返回工作台核对登录账号。');
  }
  if (status === 401) {
    const health = await request('/api/v1/health', 'GET').catch(() => null);
    if (health?.status === 401) {
      lockPage();
      location.replace('/login');
      throw new Error('登录已失效，请重新登录。');
    }
  }
  const detail = data?.error?.message ?? data?.detail;
  throw new Error(typeof detail === 'string' ? detail : '请求失败（HTTP ' + status + '），请重试。');
}

function describe(error) {
  if (error?.name === 'AbortError') return '请求超时，请核对账号列表后再试。';
  if (error instanceof TypeError) return '连接失败，请检查网络后重试。';
  return error.message;
}

function updatePagination() {
  const pages = Math.max(1, Math.ceil(accounts.length / pageSize));
  pageIndex = Math.min(pageIndex, pages - 1);
  byId('users-page').textContent = (pageIndex + 1) + ' / ' + pages;
  byId('users-prev').disabled = busy || !available || pageIndex === 0;
  byId('users-next').disabled = busy || !available || pageIndex >= pages - 1;
}

function renderUsers() {
  users.replaceChildren();
  updatePagination();
  byId('user-count').textContent = '共 ' + accounts.length + ' 个';
  accounts.slice(pageIndex * pageSize, (pageIndex + 1) * pageSize).forEach(user => {
    const row = document.createElement('li');
    const identity = document.createElement('div');
    const name = document.createElement('strong');
    const status = document.createElement('small');
    name.textContent = user.username;
    name.title = user.username;
    status.textContent = (user.role === 'admin' ? '管理员' : '成员') + ' · ' + (user.enabled ? '启用' : '停用');
    identity.append(name, status);
    row.append(identity);
    if (user.role === 'admin') {
      const link = document.createElement('a');
      link.href = '/account';
      link.textContent = '个人设置';
      row.append(link);
    } else if (user.role === 'member' && Number.isSafeInteger(user.id)) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = '编辑';
      button.setAttribute('aria-label', '编辑 ' + user.username);
      button.addEventListener('click', () => {
        closeEditor();
        selectedId = user.id;
        field(edit, 'username').value = user.username;
        field(edit, 'enabled').checked = user.enabled;
        edit.hidden = false;
        create.hidden = true;
        showStep(edit, 0);
        field(edit, 'username').focus({preventScroll: true});
      });
      row.append(button);
    }
    users.append(row);
  });
}

async function refresh() {
  const {status, data} = await request(endpoint, 'GET');
  if (status !== 200) await failure(status, data);
  if (!Array.isArray(data?.users)) throw new Error('账号列表响应格式异常。');
  accounts = data.users;
  renderUsers();
  available = true;
}

async function load() {
  if (busy) {
    refreshPending = true;
    return;
  }
  setBusy(true);
  lockPage();
  notify('正在读取账号列表…');
  try {
    await refresh();
    notify('');
  } catch (error) {
    notify(describe(error) + ' 请刷新页面重试。');
  } finally {
    setBusy(false);
    if (refreshPending) {
      refreshPending = false;
      void load();
    }
  }
}

async function save(form, id, payload) {
  setBusy(true);
  notify('正在提交…');
  let saved = false;
  try {
    const {status, data} = id === null
      ? await request(endpoint, 'POST', payload)
      : await request(endpoint + '/' + id, 'PATCH', payload);
    if (status !== (id === null ? 201 : 200)) await failure(status, data);
    if (data?.ok !== true) throw new Error('服务器响应格式异常，请刷新页面核对操作结果。');
    saved = true;
    form.reset();
    steps.set(form, 0);
    clearSecrets(form);
    closeEditor();
    lockPage();
    await refresh();
    notify(id === null ? '成员已创建。' : '成员已更新。', true);
  } catch (error) {
    notify((saved ? '已保存，刷新列表失败。' : '') + describe(error));
  } finally {
    setBusy(false);
    if (refreshPending) {
      refreshPending = false;
      void load();
    }
  }
}

function generate(generator) {
  try {
    generator();
  } catch {
    notify('浏览器无法生成安全随机内容，请手动填写。');
  }
}

byId('create-generate-username').addEventListener('click', () => generate(() => {
  const bytes = crypto.getRandomValues(new Uint8Array(6));
  field(create, 'username').value = 'great_' + Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
}));

document.querySelectorAll('[data-toggle]').forEach(button => {
  button.addEventListener('click', () => togglePassword(button, byId(button.dataset.toggle).type === 'password'));
});

for (const [prefix, form] of [['create', create], ['edit', edit]]) {
  form.querySelector('[data-next]').addEventListener('click', () => nextStep(form));
  form.querySelector('[data-back]').addEventListener('click', () => {
    notify('');
    showStep(form, Math.max(0, steps.get(form) - 1));
  });
  byId(prefix + '-generate-password').addEventListener('click', () => generate(() => {
    // A 64-character alphabet uses exactly six random bits per character.
    const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_';
    const bytes = crypto.getRandomValues(new Uint8Array(20));
    const password = Array.from(bytes, byte => alphabet[byte & 63]).join('');
    field(form, 'new_password').value = password;
    field(form, 'new_password_confirm').value = password;
    notify('已生成 20 位随机密码，请显示并妥善保存后提交。', true);
  }));
  form.addEventListener('submit', event => {
    event.preventDefault();
    if (busy || !available || (form === edit && selectedId === null)) return;
    if (staged?.matches && steps.get(form) < 2) { nextStep(form); return; }
    if (!validFields(form)) return;
    const username = field(form, 'username').value;
    const password = field(form, 'new_password').value;
    const current_password = field(form, 'current_password').value;
    if (form === create) {
      void save(form, null, {username, password, current_password});
    } else {
      void save(form, selectedId, {username, new_password: password, enabled: field(form, 'enabled').checked, current_password});
    }
  });
}

byId('edit-cancel').addEventListener('click', () => { closeEditor(); notify(''); });
byId('view-users').addEventListener('click', () => { activePane = 'users'; updateLayout(); fitUsers(); });
byId('view-editor').addEventListener('click', () => { activePane = 'editor'; updateLayout(); });
byId('users-prev').addEventListener('click', () => { if (pageIndex > 0) { pageIndex--; renderUsers(); } });
byId('users-next').addEventListener('click', () => {
  if ((pageIndex + 1) * pageSize < accounts.length) { pageIndex++; renderUsers(); }
});

function fitUsers() {
  if (users.clientHeight <= 0) return;
  const rowHeight = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--account-row-height')) || 76;
  const size = Math.max(1, Math.floor(users.clientHeight / rowHeight));
  if (pageSize !== size) { pageSize = size; renderUsers(); }
}
function onResize() { updateLayout(); fitUsers(); }
narrow?.addEventListener('change', onResize);
staged?.addEventListener('change', onResize);
window.addEventListener('resize', onResize);
if (window.ResizeObserver) new ResizeObserver(fitUsers).observe(users);
updateLayout();
window.addEventListener('pageshow', event => { if (event.persisted) void load(); });
void load();
"""
