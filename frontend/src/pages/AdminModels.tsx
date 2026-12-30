import { useCallback, useEffect, useRef, useState } from 'react'
import { Alert, Button, Checkbox, Input, Modal } from 'antd'
import { adminModels, moduleLabels, type Audit, type ModelDraft, type Module, type Overview, type Profile } from '../api/adminModels'
import './AdminModels.css'

const modules = Object.keys(moduleLabels) as Module[]
const empty: ModelDraft = {
  id: '', display_name: '', provider: '', base_url: '', model_name: '', api_key: '', modules,
  response_format: 'json_schema', thinking: null, max_tokens: 2048, connect_timeout_seconds: 10,
  read_timeout_seconds: 120, request_timeout_seconds: 180, enabled: true, is_default: false, sort_order: 100,
}
const parameters = [
  ['max_tokens', '最大输出 Token', 128, 32768], ['sort_order', '排序值', -2147483648, 2147483647],
  ['connect_timeout_seconds', '连接超时（秒）', 0.001, 60], ['read_timeout_seconds', '读取超时（秒）', 0.001, 600],
  ['request_timeout_seconds', '请求超时（秒）', 0.001, 600],
] as const
type Dialog = { kind: 'create' } | { kind: 'service'; service: Overview['service'] }
  | { kind: 'edit' | 'enabled' | 'default' | 'delete'; row: Profile }

function initialDraft(dialog: Dialog) {
  if (dialog.kind !== 'edit') return empty
  const { id, display_name, provider, base_url, model_name, modules, response_format, thinking, max_tokens,
    connect_timeout_seconds, read_timeout_seconds, request_timeout_seconds, enabled, is_default, sort_order } = dialog.row
  return { id, display_name, provider, base_url, model_name, modules, response_format, thinking, max_tokens,
    connect_timeout_seconds, read_timeout_seconds, request_timeout_seconds, enabled, is_default, sort_order, api_key: '' }
}

function validUrl(value: string) {
  try {
    const url = new URL(value)
    const host = url.hostname.replace(/\.$/, '')
    if (!/^https:\/\//i.test(value) || /[\s\\?#@]/.test(value) || url.port === '0') return false
    if (host.startsWith('[')) return /^\[[23][a-f0-9]{3}:/i.test(host) && !/^\[(2001:db8:|2002:)/i.test(host)
    if (!host.includes('.') || host.endsWith('.local') || host.endsWith('.localhost')) return false
    if (/^[\d.]+$/.test(host)) {
      const [a,b] = host.split('.').map(Number)
      return !([0,10,127].includes(a) || a >= 224 || (a === 169 && b === 254) || (a === 192 && b === 168)
        || (a === 172 && b >= 16 && b <= 31) || (a === 100 && b >= 64 && b <= 127))
    }
    return true
  } catch { return false }
}

function describe(dialog: Dialog) {
  switch (dialog.kind) {
    case 'create': return '新增云端模型'
    case 'edit': return '编辑云端模型'
    case 'enabled': return dialog.row.enabled ? '暂停模型' : '启用模型'
    case 'service': return dialog.service.enabled ? '暂停全部云端模型' : '恢复云端模型服务'
    case 'delete': return '删除模型'
    case 'default': return '设为默认'
  }
}
const message = (error: unknown) => error instanceof Error ? error.message : '请求失败，请重试。'

function ModelDialog({ dialog, close, saved }: { dialog: Dialog; close: () => void; saved: () => void }) {
  const [draft, setDraft] = useState(() => initialDraft(dialog))
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState<'save' | 'test' | null>(null)
  const [error, setError] = useState(''), [notice, setNotice] = useState('')
  const editing = dialog.kind === 'edit' || dialog.kind === 'create'
  const row = 'row' in dialog ? dialog.row : undefined
  const title = describe(dialog)
  const invalidUrl = !validUrl(draft.base_url)
  const dangerous = dialog.kind === 'delete' || (dialog.kind === 'service' && dialog.service.enabled)
  function change(values: Partial<ModelDraft>) {
    setDraft(old => ({ ...old, ...values }))
    setError(''); setNotice('')
  }
  async function submit(test = false) {
    if (busy) return
    if (editing) {
      if (invalidUrl) return setError('请填写公网 HTTPS 地址，不能包含账号、查询参数或片段。')
      if (!draft.model_name.trim()) return setError('请填写上游模型名。')
      if (!draft.api_key.trim() && (!row?.has_api_key || row.base_url !== draft.base_url.replace(/\/+$/, '')))
        return setError('新增模型或更换地址时请填写 API Key。')
      if (!test && !draft.modules.length) return setError('请至少选择一个适用模块。')
      if (!test && (!/^[A-Za-z0-9_-]{1,100}$/.test(draft.id) || draft.id === 'default'))
        return setError('ID 只能包含字母、数字、下划线和连字符，不能使用 default。')
    }
    if (!test && !password) return setError('请输入管理员当前密码。')
    setBusy(test ? 'test' : 'save'); setError(''); setNotice('')
    try {
      if (test) {
        const probe = await adminModels.draft(draft, row?.id)
        if (probe.ok) setNotice(probe.message + ' ' + probe.latency_ms + ' ms')
        else setError(probe.message)
        return
      }
      const auth = { current_password: password }
      if (dialog.kind === 'service') {
        await adminModels.write('/service', 'PATCH', { ...auth, expected_version: dialog.service.version, enabled: !dialog.service.enabled })
      } else if (dialog.kind === 'create') {
        await adminModels.write('', 'POST', { ...draft, ...auth })
      } else {
        const path = '/' + encodeURIComponent(dialog.row.id)
        const versioned = { ...auth, expected_version: dialog.row.version }
        if (dialog.kind === 'edit') await adminModels.write(path, 'PATCH', { ...draft, ...versioned })
        else if (dialog.kind === 'enabled') await adminModels.write(path + '/enabled', 'PATCH', { ...versioned, enabled: !dialog.row.enabled })
        else await adminModels.write(path + '/' + dialog.kind, 'POST', versioned)
      }
      saved()
    } catch (e) { setError(message(e)) }
    finally { setBusy(null) }
  }
  return <Modal open title={title} width={editing ? 660 : 440} footer={null} onCancel={close} closable={!busy} mask={{ closable: false }} keyboard={!busy}>
    <form className="cm-editor" onSubmit={e => { e.preventDefault(); void submit() }}>
      {editing ? <>
        <div className="cm-fields">
          <label>显示名称<Input required maxLength={100} value={draft.display_name} onChange={e => change({ display_name: e.target.value })}/></label>
          <label>模型 ID<Input required maxLength={100} readOnly={!!row} value={draft.id} onChange={e => change({ id: e.target.value })}/></label>
          <label>服务商<Input required maxLength={64} value={draft.provider} onChange={e => change({ provider: e.target.value })}/></label>
          <label>上游模型名<Input required maxLength={200} value={draft.model_name} onChange={e => change({ model_name: e.target.value })}/></label>
        </div>
        <label>公网 HTTPS Base URL<Input required value={draft.base_url} status={draft.base_url && invalidUrl ? 'error' : undefined}
          placeholder="https://api.example.com/v1" onChange={e => change({ base_url: e.target.value })}/></label>
        {draft.base_url && invalidUrl && <span className="cm-danger">仅允许公网 HTTPS 地址，不可带账号、查询参数或片段。</span>}
        <label>API Key<Input.Password aria-label="API Key" autoComplete="new-password" value={draft.api_key}
          placeholder={row?.has_api_key ? '留空保留原密钥 ' + row.api_key_tail + '，更换地址请重新填写' : '输入模型密钥'}
          onChange={e => change({ api_key: e.target.value })}/></label>
        <div className="cm-inline"><Button loading={busy === 'test'} disabled={!!busy} onClick={() => void submit(true)}>测试连接</Button>
          {notice && <span className="cm-ok" role="status">{notice}</span>}</div>
        <fieldset><legend>适用模块（至少选择一项）</legend>
          {modules.map(key => <button type="button" key={key} aria-pressed={draft.modules.includes(key)}
            onClick={() => change({ modules: draft.modules.includes(key) ? draft.modules.filter(x => x !== key) : [...draft.modules, key] })}>
            {moduleLabels[key]}</button>)}
        </fieldset>
        <details><summary>高级参数</summary><div className="cm-fields">
          <label>响应格式<select value={draft.response_format} onChange={e => change({ response_format: e.target.value as ModelDraft['response_format'] })}>
            <option>json_schema</option><option>json_object</option></select></label>
          <label>思考模式<select value={draft.thinking ?? ''} onChange={e => change({ thinking: (e.target.value || null) as ModelDraft['thinking'] })}>
            <option value="">自动</option><option value="enabled">启用</option><option value="disabled">关闭</option></select></label>
          {parameters.map(([key, label, min, max]) => <label key={key}>{label}
            <input type="number" required min={min} max={max} step={min === 0.001 ? 'any' : 1} defaultValue={draft[key]}
              onChange={e => change({ [key]: e.target.valueAsNumber })}/></label>)}
        </div></details>
        <div className="cm-inline">
          <Checkbox checked={draft.enabled} onChange={e => change({ enabled: e.target.checked, is_default: draft.is_default && (e.target.checked || !!row?.is_default) })}>启用模型</Checkbox>
          <Checkbox checked={draft.is_default} disabled={!draft.enabled || row?.is_default} onChange={e => change({ is_default: e.target.checked })}>设为默认</Checkbox>
        </div>
      </> : <p>{row && <strong>{row.display_name} · {row.id}　</strong>}
        {dialog.kind === 'delete' ? '删除后模型配置和密钥无法恢复。' : dialog.kind === 'service'
          ? '变更将同步到网页端和桌面端的所有云端模型，个人模型不受影响。' : '确认后将立即影响使用该模型的用户。'}</p>}
      <label>管理员当前密码<Input.Password aria-label="管理员当前密码" autoComplete="current-password" required value={password}
        onChange={e => { setPassword(e.target.value); setError('') }}/></label>
      {error && <Alert type="error" title={error} role="alert"/>}
      <footer><Button disabled={!!busy} onClick={close}>取消</Button>
        <Button type="primary" danger={dangerous} htmlType="submit" loading={busy === 'save'} disabled={!!busy}>{editing ? '保存模型' : '确认操作'}</Button></footer>
    </form>
  </Modal>
}

function AuditEntry({ item }: { item: Audit }) {
  const summary = JSON.parse(item.summary_json) as { enabled?: boolean; modules?: Module[]; key_changed?: boolean; count?: number }
  const labels: Record<string,string> = { seed: '首次导入模型配置', service_toggle: summary.enabled ? '恢复云端模型服务' : '暂停全部云端模型',
    toggle: summary.enabled ? '启用模型' : '暂停模型', set_default: '设为默认', create: '新增模型',
    update: summary.key_changed ? '更新模型及密钥' : '更新模型', delete: '删除模型' }
  return <li className={summary.enabled === false || item.action === 'delete' ? 'cm-caution' : ''}>
    <b>{item.actor}</b> {labels[item.action] ?? item.action} {item.profile_id}
    <small>{summary.modules?.map(key => moduleLabels[key]).join('、') ?? (item.action === 'seed' ? '共 ' + summary.count + ' 个模型' : '管理员密码验证通过')}</small>
    <time>{new Date(item.created_at).toLocaleString('zh-CN', { hour12: false })}</time>
  </li>
}

export function AdminModels() {
  const [data, setData] = useState<Overview | null>(null)
  const [error, setError] = useState(''), [status, setStatus] = useState('')
  const [dialog, setDialog] = useState<Dialog | null>(null)
  const [search, setSearch] = useState(''), [scope, setScope] = useState(''), [filter, setFilter] = useState('')
  const [testing, setTesting] = useState('')
  const sequence = useRef(0)
  const refresh = useCallback(async () => {
    const request = ++sequence.current
    try {
      const value = await adminModels.list()
      if (sequence.current === request) { setData(value); setError('') }
    } catch (e) { if (sequence.current === request) setError(message(e)) }
  }, [])
  useEffect(() => { void Promise.resolve().then(refresh) }, [refresh])
  async function test(row: Profile) {
    setTesting(row.id); setStatus('')
    try {
      const result = await adminModels.test(row.id)
      setStatus(row.display_name + ' · ' + result.message + ' ' + result.latency_ms + ' ms')
      await refresh()
    } catch (e) { setError(message(e)) }
    finally { setTesting('') }
  }
  function saved() {
    setDialog(null); setStatus('模型配置已更新。')
    window.dispatchEvent(new Event('cloud-models-changed'))
    void refresh()
  }
  const service = data?.service
  const current = data?.items.find(item => item.is_default)
  const rows = data?.items.filter(row =>
    (!scope || row.modules.includes(scope as Module)) && (!filter || filter === (row.enabled ? 'on' : 'off'))
    && [row.id, row.display_name, row.model_name, row.provider, row.base_url].some(field => field.toLowerCase().includes(search.trim().toLowerCase())))
  return <div className="cm-page">
    <div className="usage-heading">
      <div><h1>云端模型管理</h1><small>网页端与桌面端实时同步 · 仅允许公网 HTTPS API · 修改配置需验证管理员密码</small></div>
      {service && <div className="cm-inline"><Button danger={service.enabled} onClick={() => setDialog({ kind: 'service', service })}>
        {service.enabled ? '暂停全部云端模型' : '恢复云端模型服务'}</Button>
        <Button type="primary" onClick={() => setDialog({ kind: 'create' })}>＋ 新增云端模型</Button></div>}
    </div>
    {error && <Alert type="error" title={error} action={<Button onClick={refresh}>重试</Button>}/>}
    {status && <p role="status">{status}</p>}
    {!data && !error && <p role="status">正在读取模型配置…</p>}
    {data && service && <>
      {!service.enabled && <Alert type="warning" showIcon title="全部云端模型服务已暂停，恢复后将沿用各模型的启用状态。"/>}
      <div className="cm-metrics">
        <div>云端总开关<strong className={service.enabled ? 'cm-ok' : 'cm-danger'}>● {service.enabled ? '启用中' : '已暂停'}</strong></div>
        <div>启用 / 全部模型<strong>{data.items.filter(row => row.enabled).length} <small>/ {data.items.length}</small></strong></div>
        <div>当前默认模型<strong className="cm-blue">{current?.display_name ?? '按模块自动选择'}{current && !current.enabled && '（已暂停）'}</strong></div>
        <div>网络策略<strong>仅公网 HTTPS</strong></div>
      </div>
      <div className="cm-layout">
        <section><header><h2>云端模型配置列表</h2>
          <div className="cm-inline">
            <Input aria-label="搜索模型" placeholder="搜索模型或服务商" value={search} allowClear onChange={e => setSearch(e.target.value)}/>
            <select aria-label="模块筛选" value={scope} onChange={e => setScope(e.target.value)}><option value="">全部模块</option>
              {modules.map(key => <option key={key} value={key}>{moduleLabels[key]}</option>)}</select>
            <select aria-label="状态筛选" value={filter} onChange={e => setFilter(e.target.value)}><option value="">全部状态</option><option value="on">启用中</option><option value="off">已暂停</option></select>
            <Button onClick={refresh}>↻ 刷新</Button>
          </div></header>
          <div className="cm-scroll"><table><thead><tr>{['模型', '公网服务地址', '适用模块', '密钥与连通', '状态', '操作'].map(name => <th key={name}>{name}</th>)}</tr></thead>
            <tbody>{rows?.map(row => <tr key={row.id} className={row.enabled ? '' : 'cm-off'}>
              <td><b title={row.model_name}>{row.display_name}</b>{row.is_default && <em>默认</em>}<code title={row.id}>{row.id}</code></td>
              <td>{row.provider}<code title={row.base_url}>{row.base_url}</code></td>
              <td>{row.modules.map(key => <em key={key} className={'cm-' + key}>{moduleLabels[key]}</em>)}</td>
              <td>{row.api_key_tail || '未配置'}<small className={row.last_test_status === 'ok' ? 'cm-ok' : row.last_test_status === 'failed' ? 'cm-danger' : ''}
                title={row.last_test_message}>{({ ok: '● 正常', failed: '● 失败', unchecked: '未测试' })[row.last_test_status]}</small></td>
              <td><em className="cm-knowledge">{row.enabled ? '启用中' : '已暂停'}</em></td>
              <td><div className="cm-actions">
                <button disabled={!!testing} onClick={() => void test(row)}>{testing === row.id ? '…' : '测试'}</button>
                <button onClick={() => setDialog({ kind: 'edit', row })}>编辑</button>
                <button className={row.enabled ? 'cm-muted' : 'cm-ok'} onClick={() => setDialog({ kind: 'enabled', row })}>{row.enabled ? '暂停' : '启用'}</button>
                <button className="cm-danger" onClick={() => setDialog({ kind: 'delete', row })}>删除</button>
                {row.is_default ? <span>当前默认</span> : row.enabled && row.has_api_key
                  ? <button onClick={() => setDialog({ kind: 'default', row })}>设为默认</button> : <span>—</span>}
              </div></td>
            </tr>)}</tbody></table></div>
          {!rows?.length && <p className="cm-empty">{data.items.length ? '没有匹配的模型' : '暂无配置，请新增云端模型。'}</p>}
        </section>
        <section><header><h2>最近变更审计</h2><small>共 {data.audit_recent.length} 条</small></header>
          <ul>{data.audit_recent.map(item => <AuditEntry key={item.id} item={item}/>)}</ul>
        </section>
      </div>
    </>}
    {dialog && <ModelDialog dialog={dialog} close={() => setDialog(null)} saved={saved}/>}
  </div>
}
