import { useCallback, useEffect, useRef, useState } from 'react'
import { Alert, Button, Checkbox, Dropdown, Input, Modal, Select } from 'antd'
import { connectorLaunchUrl, connectorLocationParams, connectorsApi, type ConnectorAuthorization, type ConnectorDevice, type ConnectorInstaller, type ConnectorJob, type ConnectorRequest, type ConnectorService, type ServiceProvider } from '../api/connectors'
import { knowledgeApi, type KnowledgeBase, type KnowledgeParserDefinition } from '../api/knowledge'
import { toolsApi, toolError, type ToolConnection } from '../api/tools'
import { ZoteroBrowser } from './ZoteroBrowser'
import { ZoteroConnectionSetup } from './ZoteroConnectionSetup'
import { ToolServices } from './ToolServices'
import { BridgeManager } from './BridgeManager'
import { MCPServices } from './MCPServices'
import { SkillIcon } from './SkillIcon'
import './ConnectorCenter.css'

type BrowseSource = { id: string; name: string; sourceId?: string }
const terminalJobs = new Set(['succeeded', 'failed', 'cancelled', 'expired'])
const jobState = (job: ConnectorJob) => job.state || job.status || 'queued'
const dateText = (value?: number | string | null) => value ? new Date(typeof value === 'number' ? value * 1000 : value).toLocaleString('zh-CN') : '尚未检测'
const codeText = (value: string) => value.replace(/[\s-]/g, '').toUpperCase()

function shortDate(value: number | string | null | undefined, now: number) {
  if (!value) return '尚未检测'
  const time = new Date(typeof value === 'number' ? value * 1000 : value)
  return time.toDateString() === new Date(now).toDateString()
    ? time.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
    : time.toLocaleString('zh-CN', { dateStyle: 'short', timeStyle: 'short' })
}

function rememberQuery(key: string, value: string) {
  const url = new URL(window.location.href)
  url.searchParams.set(key, value)
  window.history.replaceState(window.history.state, '', url)
}
function openAssistant(requestId: string) {
  const link = document.createElement('a')
  link.href = connectorLaunchUrl(requestId)
  document.body.appendChild(link)
  try { link.click() } finally { link.remove() }
}
function installerNotice(installer: ConnectorInstaller) {
  const publisher = installer.trust_profile === 'authenticode' && installer.authenticode_verified === true
    ? '已通过 GREAT 发布校验和 Windows 发布者验证。'
    : installer.trust_profile === 'project-key' || installer.authenticode_verified === false
      ? '由 GREAT 发布校验，尚无 Windows 发布者验证；首次安装或运行时 Windows 可能提示。'
      : '由 GREAT 发布校验；Windows 发布者验证状态尚未确认，首次安装或运行时可能出现提示。'
  return publisher + '安装一次后，恢复连接无需重装。'
}
function serviceHealth(service: ConnectorService, device?: ConnectorDevice, now = Date.now()): { label: string; detail: string; ready: boolean } {
  if (device?.status === 'revoked') return { label: '授权已撤销', detail: '请在助手中重新授权这台设备。', ready: false }
  if (device?.status === 'paused' || !service.enabled) return { label: '已停用', detail: '启用后继续使用原有授权。', ready: false }
  if (!device?.online || !device.last_seen || now - device.last_seen * 1000 >= 45000) return { label: '设备离线', detail: `请在“${device?.name ?? '对应电脑'}”上打开 GREAT 连接助手。`, ready: false }
  const code = (service.health && !['error', 'unavailable'].includes(service.health) ? service.health : service.error_code || service.health || service.status).toLowerCase()
  if (service.status === 'pending_local' || code === 'pending_local' || code === 'pending_approval') return { label: '等待本机授权', detail: '请在该电脑的助手中确认 Zotero 读取范围。', ready: false }
  if (['zotero_unavailable', 'zotero_not_running', 'waiting_zotero', 'connection_refused'].includes(code)) return { label: '等待 Zotero', detail: '请打开该电脑上的 Zotero；助手会继续检测。', ready: false }
  if (['zotero_permission_required', 'local_permission_required', 'permission_denied', 'permission_required'].includes(code)) return { label: '需要本地通信权限', detail: '在 Zotero 设置 → 高级中开启“允许其他应用程序与 Zotero 通信”，然后重新检测。', ready: false }
  const checkedAt = typeof service.checked_at === 'number' ? service.checked_at * 1000 : Date.parse(service.checked_at || '')
  if (['ready', 'connected'].includes(code) && (!Number.isFinite(checkedAt) || now - checkedAt >= 60000)) return { label: '等待状态更新', detail: `最近检测：${dateText(service.checked_at)}`, ready: false }
  if (['ready', 'connected'].includes(code)) return { label: '已连接', detail: `最近检测：${dateText(service.checked_at)}`, ready: true }
  if (['installing', 'starting', 'preparing', 'updating'].includes(service.status)) return { label: '服务准备中', detail: '助手正在准备服务，请稍候。', ready: false }
  return { label: '需要检测', detail: '设备已在线，请检测 Zotero 是否可以读取。', ready: false }
}

export function ConnectorCenter() {
  const [initialParams] = useState(() => connectorLocationParams())
  const [expanded, setExpanded] = useState(false)
  const [revoking, setRevoking] = useState<ConnectorDevice | null>(null)
  const otherPanel = useRef<HTMLElement>(null)
  const bindingPanel = useRef<HTMLElement>(null)
  const [devices, setDevices] = useState<ConnectorDevice[]>([]), [services, setServices] = useState<ConnectorService[]>([])
  const [providers, setProviders] = useState<ServiceProvider[]>([]), [legacy, setLegacy] = useState<ToolConnection[]>([])
  const [installer, setInstaller] = useState<ConnectorInstaller | null>(null), [localAllowed, setLocalAllowed] = useState(false)
  const [accountName, setAccountName] = useState('')
  const [loaded, setLoaded] = useState(false), [loading, setLoading] = useState(false), [busy, setBusy] = useState(false)
  const [error, setError] = useState(''), [refreshError, setRefreshError] = useState(''), [notice, setNotice] = useState('')
  const [binding, setBinding] = useState(() => ['connector_code', 'connector_request', 'connector_authorization', 'authorization_id', 'request_id'].some(key => initialParams.has(key)))
  const [shortCode, setShortCode] = useState(() => codeText(initialParams.get('connector_code') || '')), [confirmed, setConfirmed] = useState(false)
  const [authorization, setAuthorization] = useState<ConnectorAuthorization | null>(null), [launch, setLaunch] = useState<ConnectorRequest | null>(null)
  const [now, setNow] = useState(() => Date.now()), [add, setAdd] = useState(false), [selectedDevice, setSelectedDevice] = useState('')
  const [libraryType, setLibraryType] = useState<'users' | 'groups'>('users'), [libraryId, setLibraryId] = useState('0'), [collection, setCollection] = useState('')
  const [jobs, setJobs] = useState<Record<string, string>>({}), [browse, setBrowse] = useState<BrowseSource | null>(null)
  const [advanced, setAdvanced] = useState<'cloud' | 'host' | 'connections' | 'legacy' | 'mcp' | null>(null)
  const life = useRef<AbortController | null>(null), lock = useRef(false), refreshVersion = useRef(0)
  const addition = useRef<{ signature: string; requestId: string } | null>(null)
  const updateAuthorization = useCallback((value: ConnectorAuthorization) => setAuthorization(previous => ({ ...value, user_code: value.user_code || (previous?.request_id === value.request_id ? previous.user_code : undefined) })), [])
  const current = () => life.current !== null && !life.current.signal.aborted
  const refresh = useCallback(async (signal: AbortSignal) => {
    if (signal.aborted) return
    const version = ++refreshVersion.current; setLoading(true)
    try {
      const result = await Promise.allSettled([connectorsApi.devices(signal), connectorsApi.services(signal), connectorsApi.catalog(signal), connectorsApi.installer(signal), toolsApi.connections(signal), connectorsApi.account(signal)])
      if (signal.aborted || version !== refreshVersion.current) return
      const [d, s, p, i, l, account] = result
      if (d.status === 'fulfilled') setDevices(d.value.items)
      if (s.status === 'fulfilled') setServices(s.value.items)
      if (p.status === 'fulfilled') setProviders(p.value.items)
      setInstaller(i.status === 'fulfilled' ? i.value : null)
      if (l.status === 'fulfilled') { setLegacy(l.value.items); setLocalAllowed(l.value.can_manage_local) }
      if (account.status === 'fulfilled') setAccountName(account.value.username)
      const failed = result.slice(0, 5).filter((r): r is PromiseRejectedResult => r.status === 'rejected')
      setRefreshError(failed.length ? `部分连接状态未能更新：${toolError(failed[0].reason)}` : '')
      setLoaded(true)
    } finally { if (!signal.aborted && version === refreshVersion.current) setLoading(false) }
  }, [])
  useEffect(() => {
    const controller = new AbortController(); life.current = controller
    void refresh(controller.signal)
    const params = initialParams
    const code = params.get('connector_code')
    const authorizationId = params.get('connector_authorization') || params.get('authorization_id')
    const requestId = params.get('connector_request') || params.get('request_id')
    if (code) {
      const clean = new URL(window.location.href); clean.searchParams.delete('connector_code')
      const fragment = new URLSearchParams(clean.hash.replace(/^#\??/, ''))
      if (fragment.has('connector_code')) { fragment.delete('connector_code'); clean.hash = fragment.toString() }
      window.history.replaceState(window.history.state, '', clean)
      void connectorsApi.lookup(codeText(code), controller.signal).then(value => {
        if (controller.signal.aborted) return
        setAuthorization(value); setConfirmed(false); rememberQuery('connector_authorization', value.request_id)
      }).catch(e => { if (!controller.signal.aborted) setError(toolError(e)) })
    } else if (authorizationId || requestId) {
      void (authorizationId ? connectorsApi.authorization(authorizationId, controller.signal).then(value => { if (!controller.signal.aborted) setAuthorization(value) })
        : connectorsApi.launchStatus(requestId!, controller.signal).then(value => { if (!controller.signal.aborted) setLaunch(value) }))
        .catch(e => { if (!controller.signal.aborted) setError(toolError(e)) })
    }
    return () => controller.abort()
  }, [refresh, initialParams])
  async function run(action: (signal: AbortSignal) => Promise<void>) {
    if (lock.current || !current()) return
    lock.current = true; setBusy(true); setError(''); setNotice('')
    try { await action(life.current!.signal) } catch (e) { if (current()) setError(toolError(e)) }
    finally { lock.current = false; if (current()) setBusy(false) }
  }
  const waitingAuthorization = authorization && ['pending', 'approved'].includes(authorization.status) && authorization.expires_at * 1000 > now
  const waitingLaunch = launch && !['completed', 'activated', 'expired', 'rejected'].includes(launch.status) && launch.expires_at * 1000 > now
  const pendingService = services.some(s => s.enabled && ['pending_local', 'pending_approval', 'starting', 'preparing', 'installing', 'waiting_zotero'].includes(s.health || s.status))
  const shouldPoll = !!waitingAuthorization || !!waitingLaunch || pendingService || Object.keys(jobs).length > 0
  const authorizationId = authorization?.request_id, launchId = launch?.request_id
  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    let polling = false
    async function poll() {
      if (controller.signal.aborted || polling || document.visibilityState === 'hidden') return
      polling = true
      clearTimeout(timer)
      try {
        if (waitingLaunch && launchId) {
          const next = await connectorsApi.launchStatus(launchId, controller.signal)
          if (controller.signal.aborted) return
          setLaunch(next)
          if (next.authorization_id && next.authorization_id !== authorizationId) {
            const auth = await connectorsApi.authorization(next.authorization_id, controller.signal)
            if (controller.signal.aborted) return
            setAuthorization(auth); setConfirmed(false); setBinding(true)
            rememberQuery('connector_authorization', auth.request_id)
          }
          if (next.device_id) setNotice('助手已响应，已恢复该设备的绑定。请查看设备名称与服务状态。')
        }
        if (waitingAuthorization && authorizationId) {
          const auth = await connectorsApi.authorization(authorizationId, controller.signal)
          if (controller.signal.aborted) return
          updateAuthorization(auth)
        }
        for (const [serviceId, jobId] of Object.entries(jobs)) {
          const job = await connectorsApi.job(jobId, controller.signal)
          if (controller.signal.aborted) return
          if (terminalJobs.has(jobState(job))) {
            setJobs(value => { const next = { ...value }; delete next[serviceId]; return next })
            if (jobState(job) !== 'succeeded') setError('服务检测未完成，请查看设备和 Zotero 状态后重试。')
          }
        }
        await refresh(controller.signal)
      } catch (e) { if (!controller.signal.aborted) setRefreshError(`状态暂未更新：${toolError(e)}`) }
      finally { polling = false; if (!controller.signal.aborted) timer = setTimeout(() => void poll(), shouldPoll ? 2000 : 10000) }
    }
    const visible = () => { if (document.visibilityState !== 'hidden') void poll() }
    window.addEventListener('focus', visible)
    document.addEventListener('visibilitychange', visible)
    timer = setTimeout(() => void poll(), shouldPoll ? 1500 : 10000)
    return () => { controller.abort(); clearTimeout(timer); window.removeEventListener('focus', visible); document.removeEventListener('visibilitychange', visible) }
  }, [shouldPoll, waitingAuthorization, waitingLaunch, authorizationId, launchId, jobs, refresh, updateAuthorization])
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [authorizationId, launchId])

  useEffect(() => {
    if (expanded) otherPanel.current?.scrollIntoView?.({ block: 'nearest' })
  }, [expanded, advanced])
  useEffect(() => {
    if (binding) bindingPanel.current?.scrollIntoView?.({ block: 'nearest' })
  }, [binding, authorizationId])

  function wake() {
    void run(async signal => {
      const request = launch && launch.expires_at * 1000 > Date.now() && !['expired', 'rejected'].includes(launch.status) ? launch : await connectorsApi.launch(signal)
      if (!current()) return
      setLaunch(request); setBinding(true); rememberQuery('connector_request', request.request_id)
      openAssistant(request.request_id)
    })
  }
  function lookup() {
    void run(async signal => {
      const value = await connectorsApi.lookup(codeText(shortCode), signal)
      if (!current()) return
      setAuthorization(value); setConfirmed(false); rememberQuery('connector_authorization', value.request_id)
    })
  }
  function decide(decision: 'approve' | 'reject') {
    if (!authorization || (decision === 'approve' && !confirmed)) return
    void run(async signal => {
      await connectorsApi.decide(authorization.request_id, decision, signal)
      const value = await connectorsApi.authorization(authorization.request_id, signal)
      if (!current()) return
      updateAuthorization(value); setConfirmed(false)
      setNotice(decision === 'approve' ? '已确认设备绑定，等待助手完成激活；读取资料仍需在助手中授权。' : '已拒绝此次绑定请求。')
      await refresh(signal)
    })
  }
  function addZotero() {
    const payload = { device_id: selectedDevice, provider_id: 'great-zotero', name: 'Zotero', scope: { library_type: libraryType, library_id: libraryId.trim(), collection_key: collection.trim() } }
    if (services.some(service => service.device_id === payload.device_id && service.provider_id === payload.provider_id && service.scope.library_type === payload.scope.library_type && service.scope.library_id === payload.scope.library_id && service.scope.collection_key === payload.scope.collection_key)) {
      setAdd(false); setNotice('这台设备已经添加了相同范围的 Zotero，请使用现有服务。'); return
    }
    const signature = JSON.stringify(payload)
    if (addition.current?.signature !== signature) addition.current = { signature, requestId: crypto.randomUUID() }
    void run(async signal => {
      await connectorsApi.addService({ ...payload, request_id: addition.current!.requestId }, signal)
      if (!current()) return
      setAdd(false); setNotice('已添加 Zotero。请在所选电脑的助手中确认读取范围；无须重新安装。')
      await refresh(signal)
    })
  }
  function testService(serviceId: string) {
    void run(async signal => {
      const job: ConnectorJob = await connectorsApi.test(serviceId, crypto.randomUUID(), signal)
      if (!current()) return
      const jobId = job.job_id || job.id
      if (!terminalJobs.has(jobState(job)) && jobId) setJobs(value => ({ ...value, [serviceId]: jobId }))
      else if (jobState(job) === 'failed') setError('检测未通过，请检查 Zotero 和本地通信设置。')
      await refresh(signal)
    })
  }
  const availableDevices = devices.filter(d => d.status !== 'revoked')
  const serviceConnections = new Set(services.map(s => s.legacy_connection_id))
  const oldConnections = legacy.filter(c => !serviceConnections.has(c.id) && (c.backend !== 'local' || localAllowed))
  const authorizationExpired = authorization && (authorization.status === 'expired' || (['pending', 'approved'].includes(authorization.status) && authorization.expires_at * 1000 <= now))
  return <section className="connector-center" aria-label="连接中心">
    <Button className="connector-refresh" type="text" aria-label="刷新状态" disabled={loading || busy}
      icon={<SkillIcon name="refresh" />} onClick={() => { if (life.current) void refresh(life.current.signal) }}>
      <span>{loading ? '正在检测…' : '刷新状态'}</span>
    </Button>
    {error && <Alert role="alert" type="error" title={error} />}
    {refreshError && <Alert role="status" type="warning" title={refreshError} />}
    {notice && <Alert role="status" type="info" title={notice} />}
    {!loaded && <p role="status">正在检查已有设备与服务…</p>}

    <section className="connector-assistant" aria-label="GREAT 连接助手">
      <div><h3>GREAT 连接助手</h3><p>浏览和导入已授权的本地 Zotero 文献。</p></div>
      <div className="connector-actions">
        {installer?.available && <a href={connectorsApi.installerUrl} download="GREAT-Connector-Setup.exe"
          aria-describedby="connector-installer-notice" title={installer.version ? `Windows 助手 ${installer.version}` : '首次安装'}>
          <SkillIcon name="download" />下载 Windows 版
        </a>}
        <Button type="primary" aria-label="打开 GREAT 连接助手" disabled={busy} onClick={wake}>
          打开连接助手<SkillIcon name="open" />
        </Button>
      </div>
      {installer?.available
        ? <p id="connector-installer-notice" className="connector-muted">{installerNotice(installer)}</p>
        : loaded && <p className="connector-muted">{installer ? 'Windows 安装程序暂未发布。已有助手可继续使用，也可连接云端或远程服务。' : '暂时无法确认安装程序状态，请刷新后重试。'}</p>}
    </section>

    {binding && <section ref={bindingPanel} className="connector-binding" aria-label="绑定电脑"><div className="connector-section-heading"><h3>绑定电脑</h3><Button size="small" onClick={() => setBinding(false)}>收起</Button></div>
      {launch && <div role="status" className="connector-launch-status"><p>{launch.device_id ? '助手已响应。绑定设备不一定是当前浏览器所在电脑，请核对设备名称。' : launch.expires_at * 1000 <= now ? '唤起请求已过期，可再次打开助手。' : '等待助手响应… 浏览器可能需要你确认打开应用。'}</p><p>没有弹出窗口时，可从开始菜单手动打开 GREAT 连接助手，再输入它显示的短码。无需重新安装。</p></div>}
      <form className="connector-code-form" onSubmit={event => { event.preventDefault(); lookup() }}><label htmlFor="connector-short-code">助手显示的配对码</label><div><Input id="connector-short-code" aria-label="助手配对码" autoComplete="off" spellCheck={false} placeholder="XXXX-XXXX" maxLength={12} value={shortCode} disabled={busy} onChange={event => { setShortCode(event.target.value.toUpperCase()); setConfirmed(false) }} /><Button htmlType="submit" disabled={busy || !/^[A-Z0-9]{8}$/.test(codeText(shortCode))}>核对设备</Button></div><p>短码由助手生成。过期后在助手中获取新码即可。</p></form>
      {authorization && <div className="connector-authorization" aria-label="设备授权确认"><dl><div><dt>绑定账号</dt><dd>{accountName || '当前登录账号'}</dd></div><div><dt>设备名称</dt><dd>{authorization.name}</dd></div>{authorization.user_code && <div><dt>配对码</dt><dd><code>{authorization.user_code}</code></dd></div>}<div><dt>授权有效期</dt><dd>{dateText(authorization.expires_at)}</dd></div></dl>
        {authorizationExpired ? <p role="status">配对码已过期。请在助手中获取新码，安装程序可以继续使用。</p> : authorization.status === 'pending' ? <><p>确认后将这台设备绑定到当前登录账号。资料目录和服务读取范围将在助手中另行确认。</p><Checkbox checked={confirmed} disabled={busy} onChange={event => setConfirmed(event.target.checked)}>这是我发起的连接，设备信息正确</Checkbox><div className="connector-actions"><Button type="primary" disabled={busy || !confirmed} onClick={() => decide('approve')}>确认绑定</Button><Button disabled={busy} onClick={() => decide('reject')}>拒绝请求</Button></div></> : <p role="status">{authorization.status === 'approved' ? '网页已批准，等待助手完成绑定。' : authorization.status === 'activated' ? '设备绑定已完成。现在可以为该设备添加 Zotero 服务。' : '已拒绝此次绑定。'}</p>}
      </div>}
      <details>
        <summary>旧版连接包提示“已过期”</summary>
        <p>若窗口标题为“GREAT Zotero 连接助手”，旧版的首次授权码只有五分钟有效期。使用上方的 Windows 安装程序，在开始菜单打开 GREAT Connector，再核对设备授权。</p>
        <p>新版配对码过期后，在助手中获取新码即可，无需重装。已绑定的设备和已导入的文献会保留。</p>
      </details>
    </section>}

    <section aria-label="资料与服务">
      <div className="connector-section-heading">
        <h3>资料与服务</h3>
        <Button type="link" icon={<SkillIcon name="add" />}
          disabled={!loaded || busy || !providers.some(p => p.provider_id === 'great-zotero')}
          onClick={() => { setAdd(true); setSelectedDevice(availableDevices.length === 1 ? availableDevices[0].device_id : '') }}>
          添加 Zotero
        </Button>
      </div>
      {loaded && !services.length && !oldConnections.length &&
        <p className="connector-empty">{availableDevices.length ? '已绑定电脑，可以添加 Zotero 服务。' : '先绑定电脑，再添加 Zotero。也可以在下方连接云端资料库。'}</p>}
      <div className="connector-list">
        {services.map(service => {
          const device = devices.find(d => d.device_id === service.device_id)
          const health = serviceHealth(service, device, now)
          const library = service.scope.library_type === 'groups' ? '群组库' : '个人库'
          const checking = !!jobs[service.id]
          return <article className="connector-row" key={service.id}>
            <span className="connection-mark zotero" aria-hidden="true">Z</span>
            <div className="connection-info">
              <div className="connection-name">
                <h4>{service.name} {library}</h4>
                <span className={health.ready ? 'connection-state ready' : 'connection-state'}>{health.label}</span>
              </div>
              <p>{device?.name ?? '设备名称待确认'}
                {health.ready && <span title={health.detail}>最近检测 {shortDate(service.checked_at, now)}</span>}
              </p>
              {!health.ready && <p className="connection-recovery">{health.detail}</p>}
              {checking && <p role="status">正在检测…</p>}
            </div>
            <div className="connection-controls">
              <Button disabled={!health.ready || !service.legacy_connection_id} onClick={() => setBrowse({
                id: service.legacy_connection_id, name: `${service.name} · ${device?.name ?? '已绑定设备'}`, sourceId: service.source_id,
              })}>浏览资料</Button>
              <Dropdown trigger={['click']} menu={{ items: [
                { key: 'test', label: checking ? '正在检测…' : '检测服务',
                  disabled: busy || checking || !device?.online || device.status !== 'active' || !service.enabled || service.status === 'pending_local',
                  onClick: () => testService(service.id) },
                { key: 'state', label: service.enabled ? '停用服务' : '启用服务', disabled: busy || device?.status === 'revoked',
                  onClick: () => void run(async signal => {
                    await connectorsApi.serviceState(service.id, !service.enabled, signal)
                    await refresh(signal)
                  }) },
              ] }}>
                <Button type="text" aria-label={`管理服务 ${service.name} ${device?.name ?? ''}`} icon={<SkillIcon name="more" />} />
              </Dropdown>
            </div>
          </article>
        })}
        {oldConnections.map(connection => <article className="connector-row" key={connection.id}>
          <span className="connection-mark" aria-hidden="true">Z</span>
          <div className="connection-info">
            <div className="connection-name"><h4>{connection.name}</h4>
              <span className="connection-state">{!connection.enabled ? '已停用' : connection.status === 'connected' ? '最近检测通过' : '需要检测'}</span>
            </div>
            <p>{connection.backend === 'web' ? 'Zotero 云端' : connection.backend === 'local' ? '后台主机（管理员配置）' : '已配对电脑（旧版助手）'}
              <span>最近检测 {dateText(connection.checked_at)}</span>
            </p>
          </div>
          <div className="connection-controls">
            <Button disabled={!connection.enabled} onClick={() => setBrowse({ id: connection.id, name: connection.name })}>浏览资料</Button>
            <Button type="text" onClick={() => { setExpanded(true); setAdvanced('connections') }}>管理连接</Button>
          </div>
        </article>)}
      </div>
    </section>

    <section aria-label="我的设备">
      <div className="connector-section-heading">
        <h3>我的设备{loaded && <span className="connector-count">{availableDevices.length}</span>}</h3>
        <Button type="link" icon={<SkillIcon name="add" />} aria-expanded={binding} aria-label="手动绑定电脑"
          onClick={() => { setBinding(value => !value); setConfirmed(false) }}>绑定电脑</Button>
      </div>
      {loaded && !devices.length && <p className="connector-empty">还没有绑定电脑。打开连接助手，或输入助手显示的配对码。</p>}
      <div className="connector-list">
        {devices.map(device => {
          const revoked = device.status === 'revoked'
          const paused = device.status === 'paused'
          const online = device.status === 'active' && device.online && !!device.last_seen && now - device.last_seen * 1000 < 45000
          return <article className="connector-row" key={device.device_id}>
            <span className={online ? 'connection-mark online' : 'connection-mark'}><SkillIcon name="device" /></span>
            <div className="connection-info">
              <div className="connection-name">
                <h4>{device.name}</h4>
                <span className={online ? 'connection-state ready' : 'connection-state'}>
                  {revoked ? '授权已撤销' : paused ? '已暂停' : online ? '在线' : '离线'}
                </span>
              </div>
              <p>{device.platform}<span title={`连接助手 ${device.version || '版本待确认'} · 最近在线 ${dateText(device.last_seen)}`}>
                {online ? `连接助手 ${device.version || '版本待确认'}` : device.last_seen ? `最近在线 ${shortDate(device.last_seen, now)}` : '尚未检测到设备'}
              </span></p>
            </div>
            {!revoked && <Dropdown trigger={['click']} menu={{ items: [
              { key: 'pause', label: paused ? '恢复设备' : '暂停设备', disabled: busy,
                onClick: () => void run(async signal => {
                  await connectorsApi.deviceState(device.device_id, paused ? 'active' : 'paused', signal)
                  await refresh(signal)
                }) },
              { key: 'revoke', label: '撤销授权', danger: true, disabled: busy, onClick: () => setRevoking(device) },
            ] }}>
              <Button type="text" aria-label={`管理设备 ${device.name}`} className="device-actions">管理<SkillIcon name="down" /></Button>
            </Dropdown>}
          </article>
        })}
      </div>
    </section>

    <section className="connector-other" ref={otherPanel} aria-label="其他连接方式">
      <button type="button" aria-label="其他连接方式" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}>
        其他连接方式<small>Zotero 云端、远程 MCP 服务等</small><SkillIcon name="down" />
      </button>
      {expanded && <div className="connector-advanced">
        <p>云端和远程服务不需要本机助手。后台主机来源仅供获准管理员配置。</p>
        <div className="connector-actions">
          <Button onClick={() => setAdvanced('cloud')}>Zotero 云端</Button>
          {localAllowed && <Button onClick={() => setAdvanced('host')}>后台主机来源</Button>}
          <Button onClick={() => setAdvanced('mcp')}>远程 MCP 服务</Button>
          <Button onClick={() => setAdvanced('connections')}>管理现有连接</Button>
          <Button onClick={() => setAdvanced('legacy')}>旧版设备管理</Button>
        </div>
        {advanced === 'cloud' || advanced === 'host'
          ? <ZoteroConnectionSetup key={advanced} backend={advanced === 'cloud' ? 'web' : 'local'}
              onCancel={() => setAdvanced(null)} onComplete={() => { setAdvanced(null); if (life.current) void refresh(life.current.signal) }} />
          : advanced === 'connections' ? <ToolServices advancedOnly />
          : advanced === 'legacy' ? <BridgeManager existingOnly />
          : advanced === 'mcp' ? <MCPServices manage /> : null}
      </div>}
    </section>

    <Modal open={!!revoking} title={`撤销“${revoking?.name}”的授权？`} okText="撤销授权" cancelText="取消"
      okButtonProps={{ danger: true }} confirmLoading={busy} onCancel={() => { if (!busy) setRevoking(null) }}
      onOk={() => {
        if (!revoking) return
        const id = revoking.device_id
        setRevoking(null)
        void run(async signal => { await connectorsApi.revoke(id, signal); await refresh(signal) })
      }}>
      已导入文献会保留。以后读取该电脑需要重新授权。
    </Modal>

    <Modal open={add} title="添加 Zotero 服务" footer={null} onCancel={() => { if (!busy) setAdd(false) }} destroyOnHidden><form className="connector-add-form" onSubmit={event => { event.preventDefault(); addZotero() }}><p>Zotero 服务已包含在 GREAT 助手中。添加后，请到所选电脑确认允许读取的目录。</p><label>选择设备<Select aria-label="Zotero 服务设备" virtual={false} value={selectedDevice || undefined} disabled={busy} placeholder="请选择已绑定电脑" onChange={setSelectedDevice} options={availableDevices.map(d => ({ value: d.device_id, label: `${d.name}${d.status === 'paused' ? '（已暂停）' : d.online ? '' : '（离线）'}`, disabled: d.status !== 'active' }))} /></label>{!availableDevices.length && <p>请先绑定电脑。无需在本步骤下载程序。</p>}<details><summary>库与分类范围（可选）</summary><label>文献库类型<Select aria-label="服务文献库类型" virtual={false} value={libraryType} onChange={value => { setLibraryType(value); setLibraryId(value === 'users' ? '0' : '') }} options={[{ value: 'users', label: '个人库' }, { value: 'groups', label: '群组库' }]} /></label><label>文献库 ID<Input aria-label="服务文献库 ID" value={libraryId} maxLength={20} onChange={event => setLibraryId(event.target.value)} /></label><label>限定分类<Input aria-label="服务限定分类" value={collection} maxLength={8} placeholder="留空读取整个库" onChange={event => setCollection(event.target.value.toUpperCase())} /></label></details><div className="connector-actions"><Button type="primary" htmlType="submit" disabled={busy || !selectedDevice || !/^\d{1,20}$/.test(libraryId) || !/^(?:[A-Z0-9]{8})?$/.test(collection)}>添加并等待本机确认</Button><Button disabled={busy} onClick={() => setAdd(false)}>取消</Button></div></form></Modal>
    <Modal open={!!browse} title={browse?.name ?? '浏览资料'} footer={null} onCancel={() => setBrowse(null)} width="min(1100px, 96vw)" destroyOnHidden>{browse && <ConnectorLibrary key={browse.id} source={browse} />}</Modal>
  </section>
}

function ConnectorLibrary({ source }: { source: BrowseSource }) {
  const [bases, setBases] = useState<KnowledgeBase[]>([]), [parsers, setParsers] = useState<KnowledgeParserDefinition[]>([])
  const [target, setTarget] = useState(''), [error, setError] = useState(''), [notice, setNotice] = useState(''), [showTargets, setShowTargets] = useState(false)
  const [ready, setReady] = useState(false)
  useEffect(() => {
    if (!showTargets) return
    const c = new AbortController()
    void Promise.all([knowledgeApi.listBases(c.signal), knowledgeApi.listParsers(c.signal)]).then(([b, p]) => { if (!c.signal.aborted) { setBases(b.items.filter(row => row.can_manage)); setParsers(p.items); setReady(true) } }).catch(e => { if (!c.signal.aborted) setError(toolError(e)) })
    return () => c.abort()
  }, [showTargets])
  const base = bases.find(row => row.id === target)
  return <div className="connector-library">
    <div className="connector-actions">
      {source.sourceId ? <Button onClick={() => setShowTargets(value => !value)}>加入文献库</Button> : <Button href="?workspace=knowledge">加入文献库</Button>}
      <a href="?workspace=knowledge">前往文献知识库</a><a href="?workspace=research">前往科研工作区</a>
    </div>
    {error && <Alert type="error" role="alert" title={error} />}{notice && <Alert type="success" role="status" title={notice} />}
    {showTargets && <div className="connector-import-target">
      <label>选择目标文献库<Select aria-label="目标文献库" virtual={false} value={target || undefined} placeholder="请选择文献库" onChange={setTarget} options={[...bases].sort((a, b) => Number(b.visibility === 'private') - Number(a.visibility === 'private')).map(b => ({ value: b.id, label: `${b.name} · ${b.visibility === 'private' ? '仅自己可见' : '团队共享'}` }))} /></label>
      <p>{ready && !bases.length ? '尚无可导入的文献库，请前往文献知识库新建。' : '选定目标后，在文献附件旁选择“导入并解析”。导入后可在文献知识库或科研工作区使用。'}</p>
    </div>}
    <ZoteroBrowser initialConnectionId={source.id} sourceId={source.sourceId} baseId={base?.id ?? ''} canManage={!!source.sourceId && !!base && showTargets && parsers.some(p => p.available)} privateLibrary={base?.visibility === 'private'} parsers={parsers} onImported={() => setNotice(`文献已加入“${base?.name}”，正在解析。`)} />
  </div>
}
