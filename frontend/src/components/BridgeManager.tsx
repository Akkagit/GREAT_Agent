import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Checkbox, Input, Popconfirm, Select, Tag } from 'antd'
import { browserConfig } from '../api/client'
import { bridgeCommands, type BridgeShell } from './zoteroBridgeCommands'
import { ZoteroSimpleConnect } from './ZoteroSimpleConnect'
import './ZoteroDeviceWizard.css'

const root = `${browserConfig.apiBaseUrl}/tool-bridge`
type Device = { connection_id: string; name: string; last_seen: number; revoked: number; online: boolean }
type Pairing = { pairing_id: string; code: string; expires_in: number; expires_at?: number }
type PairStatus = { status: 'pending' | 'paired' | 'expired'; connection_id?: string; online?: boolean; revoked?: boolean | number; enabled?: boolean }
interface Props { setup?: boolean; existingOnly?: boolean; onChanged?: () => void; onCancel?: () => void; onConnected?: (connectionId: string) => void }

async function request<T>(path: string, method = 'GET', body?: unknown, signal?: AbortSignal, base = root): Promise<T> {
  const response = await fetch(base + path, { method, signal, cache: 'no-store', ...(body === undefined ? {} : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }) })
  const value = await response.json().catch(() => null)
  if (!response.ok) throw new Error(value?.error?.message ?? (typeof value?.detail === 'string' ? value.detail : `电脑连接请求失败（${response.status}）。`))
  return value as T
}

export function BridgeManager({ setup = false, existingOnly = false, onChanged, onCancel, onConnected }: Props) {
  const [devices, setDevices] = useState<Device[]>([]), [adding, setAdding] = useState(false)
  const [manual, setManual] = useState(false)
  const [error, setError] = useState(''), [busy, setBusy] = useState(false)
  const active = useRef(true), controller = useRef<AbortController | null>(null)
  useEffect(() => {
    active.current = true
    if (!setup) {
      const c = new AbortController(); controller.current = c
      request<{ items: Device[] }>('/devices', 'GET', undefined, c.signal).then(v => { if (!c.signal.aborted) setDevices(v.items) })
        .catch(e => { if (!c.signal.aborted) setError(e.message) })
    }
    return () => { active.current = false; controller.current?.abort() }
  }, [setup])
  async function refresh(remove?: string) {
    if (busy) return
    const c = new AbortController(); controller.current?.abort(); controller.current = c
    setBusy(true); setError('')
    try {
      if (remove) await request('/devices/' + encodeURIComponent(remove), 'DELETE', undefined, c.signal)
      const result = await request<{ items: Device[] }>('/devices', 'GET', undefined, c.signal)
      if (!c.signal.aborted && active.current) { setDevices(result.items); if (remove) onChanged?.() }
    } catch (e) { if (!c.signal.aborted && active.current) setError(e instanceof Error ? e.message : '电脑连接请求失败。') }
    finally { if (!c.signal.aborted && active.current) setBusy(false) }
  }
  const finish = (id: string) => {
    onChanged?.(); onConnected?.(id)
    if (!setup) { setAdding(false); void refresh() }
  }
  if (setup || adding) return manual ? <><button className="zotero-back-link" onClick={() => setManual(false)}>← 返回简易连接</button><DeviceWizard onCancel={() => { setAdding(false); onCancel?.() }} onConnected={finish} /></>
    : <ZoteroSimpleConnect onManual={() => setManual(true)} onCancel={() => { setAdding(false); onCancel?.() }} onConnected={finish} />
  return <section className="zotero-tools" aria-label="已配对电脑">
    <div className="zotero-heading"><h3>{existingOnly ? '旧版已配对电脑' : '已配对电脑'}</h3><div className="zotero-actions">{!existingOnly && <Button onClick={() => { setManual(false); setAdding(true) }}>连接另一台电脑</Button>}<Button disabled={busy} onClick={() => void refresh()}>刷新设备</Button></div></div>
    {existingOnly && <p>旧版助手和已保存授权仍可使用。新设备请在连接中心通过通用助手绑定。</p>}
    <p>实时浏览需要对应电脑的 Zotero 和连接程序在线。已导入网站的文献仍可继续使用。</p>
    {error && <Alert type="error" role="alert" title={error} />}
    {!devices.length && !error && <p>尚未配对电脑。</p>}
    {devices.map(device => <article className="zotero-connection" key={device.connection_id}><strong>{device.name}</strong><Tag>{device.revoked ? '已撤销' : device.online ? '在线' : '离线'}</Tag><Popconfirm title="撤销此电脑的访问？" description="已导入网站的文献会保留。" okText="撤销" cancelText="取消" onConfirm={() => refresh(device.connection_id)}><Button size="small" danger disabled={busy || !!device.revoked}>撤销设备</Button></Popconfirm></article>)}
  </section>
}

function Command({ label, value }: { label: string; value: string }) {
  const [copied, setCopied] = useState(false), [error, setError] = useState(false)
  async function copy() {
    try { await navigator.clipboard.writeText(value); setCopied(true); setError(false) }
    catch { setError(true) }
  }
  return <div className="zotero-device-command"><div><strong>{label}</strong><Button size="small" aria-label={'复制' + label} onClick={() => void copy()}>{copied ? '已复制' : '复制命令'}</Button></div><pre aria-label={label} tabIndex={0}>{value}</pre>{error && <p role="status">浏览器未允许复制，请选中上方命令后复制。</p>}</div>
}

function PairCode({ code }: { code: string }) {
  const [copied, setCopied] = useState(false), [error, setError] = useState(false)
  async function copy() {
    try { await navigator.clipboard.writeText(code); setCopied(true); setError(false) }
    catch { setError(true) }
  }
  return <><code>{code}</code><Button size="small" onClick={() => void copy()}>{copied ? '配对码已复制' : '复制配对码'}</Button>{error && <span role="status">请选中配对码后手动复制。</span>}</>
}

function DeviceWizard({ onCancel, onConnected }: { onCancel: () => void; onConnected: (id: string) => void }) {
  const [step, setStep] = useState(0), [name, setName] = useState('我的电脑'), [directories, setDirectories] = useState('')
  const [library, setLibrary] = useState('0'), [scope, setScope] = useState(''), [libraryType, setLibraryType] = useState<'users' | 'groups'>('users')
  const [shell, setShell] = useState<BridgeShell>('cmd')
  const [zoteroReady, setZoteroReady] = useState(false), [clientReady, setClientReady] = useState(false)
  const [pairing, setPairing] = useState<Pairing | null>(null), [now, setNow] = useState(() => Date.now())
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [connected, setConnected] = useState<string | null>(null)
  const active = useRef(true), generation = useRef(0), controller = useRef<AbortController | null>(null), lock = useRef(false)
  const pending = useRef(new Set<AbortController>())
  const roots = directories.split(/\r?\n/).map(value => value.trim()).filter(Boolean)
  const validRoots = roots.length > 0 && roots.every(value => [...value].every(char => char.charCodeAt(0) >= 32 && char.charCodeAt(0) !== 127) && /^(?:[a-z]:[\\/].+|\\\\[^\\]+\\[^\\]+[\\/].+|\/[^/].*)$/i.test(value))
  const valid = zoteroReady && clientReady && name.trim() && /^\d{1,20}$/.test(library) && /^(?:[A-Z0-9]{8})?$/.test(scope) && validRoots
  useEffect(() => {
    const owned = pending.current
    active.current = true
    return () => { active.current = false; owned.forEach(c => c.abort()) }
  }, [])
  useEffect(() => {
    if (!pairing) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [pairing])
  const remaining = pairing ? Math.max(0, Math.ceil(((pairing.expires_at ?? 0) * 1000 - now) / 1000)) : 0
  const filename = 'zotero-device-' + (pairing?.pairing_id.replace(/[^a-zA-Z0-9-]/g, '') ?? 'new') + '.json'
  const loopback = window.location.protocol === 'http:' && ['127.0.0.1', 'localhost'].includes(window.location.hostname)
  const commands = bridgeCommands(shell, { filename, server: window.location.origin, libraryType, library, scope, roots, loopback })
  function cancel() { generation.current++; controller.current?.abort(); active.current = false; onCancel() }
  async function run(work: (c: AbortController, current: () => boolean) => Promise<void>) {
    if (lock.current || !active.current) return
    lock.current = true
    const c = new AbortController(), ticket = ++generation.current
    controller.current?.abort(); controller.current = c; pending.current.add(c)
    const current = () => active.current && !c.signal.aborted && generation.current === ticket
    setBusy(true); setError('')
    try { await work(c, current) }
    catch (e) { if (current()) setError(e instanceof Error ? e.message : '电脑连接请求失败。') }
    finally { pending.current.delete(c); lock.current = false; if (current()) setBusy(false) }
  }
  function generate() {
    void run(async (c, current) => {
      const result = await request<Pairing>('/pairings', 'POST', { name: name.trim(), library_type: libraryType, library_id: library, collection_key: scope }, c.signal)
      if (!current()) return
      if (!result.pairing_id || !result.code || !Number.isFinite(result.expires_in)) throw new Error('配对服务未准备好，请刷新页面后重试。')
      setPairing({ ...result, expires_at: result.expires_at ?? Date.now() / 1000 + result.expires_in }); setNow(Date.now()); setConnected(null)
    })
  }
  function verify() {
    if (!pairing) return
    void run(async (c, current) => {
      const status = await request<PairStatus>('/pairings/' + encodeURIComponent(pairing.pairing_id), 'GET', undefined, c.signal)
      if (!current()) return
      if (status.status === 'expired') throw new Error('配对码已过期，请返回配对步骤重新生成。')
      if (status.status !== 'paired' || !status.connection_id) throw new Error('这台电脑尚未完成配对。请执行配对命令，在客户端提示时输入配对码。')
      if (status.revoked || status.enabled === false) throw new Error('此电脑连接已停用或撤销，请重新连接。')
      const list = await request<{ items: Device[] }>('/devices', 'GET', undefined, c.signal)
      if (!current()) return
      const exact = list.items.find(device => device.connection_id === status.connection_id)
      if (!exact || exact.revoked || !exact.online) throw new Error('这台电脑已配对，连接程序尚未在线。请运行“启动连接程序”命令，并保持 Zotero 打开。')
      const tested = await request<{ status: string }>('/zotero/connections/' + encodeURIComponent(status.connection_id) + '/test', 'POST', undefined, c.signal, `${browserConfig.apiBaseUrl}/tool-services`)
      if (!current()) return
      if (tested.status !== 'connected') throw new Error('电脑已在线，但无法读取 Zotero。请检查本地通信设置后重试。')
      setConnected(status.connection_id)
    })
  }
  function back() {
    if (step === 1) { setPairing(null); setConnected(null) }
    setStep(Math.max(0, step - 1)); setError('')
  }
  return <section className="zotero-device-wizard" aria-label="本机 Zotero 连接向导" aria-busy={busy}>
    <header><h3>连接我的电脑</h3><p>读取你正在操作的这台电脑中的 Zotero。换到新电脑时，需要在新电脑配对。</p></header>
    <ol className="zotero-device-steps" aria-label="电脑连接步骤">{['准备电脑', '授权配对', '检测连接'].map((label, index) => <li key={label} aria-current={index === step ? 'step' : undefined}><span>{index + 1}</span>{label}</li>)}</ol>
    <p className="zotero-device-lifecycle">首次需要配对；以后使用时打开 Zotero 并运行连接程序，已导入网站的文献可随时使用。</p>
    {error && <Alert type="error" role="alert" title={error} />}
    {step === 0 && <div className="zotero-device-body">
      <section className="zotero-device-instruction"><h4>1. 打开本机 Zotero</h4><p>在 Zotero 的“设置 → 高级”开启“允许其他应用程序与 Zotero 通信”。</p><Checkbox checked={zoteroReady} onChange={e => setZoteroReady(e.target.checked)}>已打开 Zotero 并开启本地通信</Checkbox></section>
      <section className="zotero-device-instruction"><h4>2. 准备电脑连接程序</h4><p>下载并解压 ZIP，在这台电脑安装 Python 3.11 或更高版本。当前客户端需要 Python 运行。</p><Button href={root + '/client'}>下载电脑连接程序 ZIP</Button><Checkbox checked={clientReady} onChange={e => setClientReady(e.target.checked)}>已解压客户端并准备好 Python 3.11 或更高版本</Checkbox></section>
      <section className="zotero-device-instruction"><h4>3. 选择读取范围</h4><label>设备名称<Input aria-label="设备名称" value={name} onChange={e => setName(e.target.value)} maxLength={100} /></label>
        <label>本机附件文件夹<Input.TextArea aria-label="本机附件文件夹" value={directories} onChange={e => setDirectories(e.target.value)} rows={2} placeholder={'例如 C:\\Users\\你的用户名\\Zotero\\storage'} /></label><p>在 Zotero 设置中查看“数据存储位置”，找到其中的 storage 文件夹并复制完整路径。链接附件可另加目录，每行一个。</p><p>文件夹由你指定，浏览器不会自动读取本机目录。</p>
        {directories && !validRoots && <p role="status">请输入本机附件文件夹的完整路径。</p>}
        <details><summary>高级：群组库与限定分类</summary><div className="zotero-device-advanced"><label>设备文献库类型<Select aria-label="设备文献库类型" virtual={false} value={libraryType} onChange={value => { setLibraryType(value); setLibrary(value === 'users' ? '0' : '') }} options={[{ value: 'users', label: '个人库' }, { value: 'groups', label: '群组库' }]} /></label><label>设备文献库 ID<Input aria-label="设备文献库 ID" value={library} onChange={e => setLibrary(e.target.value)} maxLength={20} /></label><label>限定分类（可选）<Input aria-label="设备限定分类" value={scope} onChange={e => setScope(e.target.value.toUpperCase())} maxLength={8} placeholder="8 位分类 key" /></label></div></details>
      </section>
    </div>}
    {step === 1 && <div className="zotero-device-body">
      <section className="zotero-device-instruction"><h4>先打开正确的命令窗口</h4><p>在已解压的客户端文件夹里双击 open-client.cmd，会打开 CMD 并自动进入正确目录。旧下载包没有此文件时，可在解压文件夹的地址栏输入 cmd 后回车。</p><p>不要直接在 C:\Users\你的用户名 下执行。窗口所在目录必须包含 great-zotero-bridge.py。</p>
        <label className="zotero-command-shell">你打开的命令窗口<select aria-label="命令行窗口" value={shell} onChange={e => setShell(e.target.value as BridgeShell)}><option value="cmd">Windows 命令提示符（CMD）</option><option value="powershell">Windows PowerShell</option></select></label></section>
      <Command key={'check-' + shell} label="检查客户端目录" value={shell === 'cmd' ? 'dir "great-zotero-bridge.py"' : "Get-Item -LiteralPath '.\\great-zotero-bridge.py'"} />
      <p>上面的检查应显示 great-zotero-bridge.py 文件；若提示找不到，请先打开解压目录再继续。</p>
      <Command label="安装客户端依赖" value="python -m pip install httpx" />
      <section className="zotero-device-instruction"><h4>生成一次性配对码</h4><p>{name} · {libraryType === 'users' ? '个人库' : '群组库'} {library}{scope && ' · 分类 ' + scope}</p><Button aria-label={pairing ? '重新生成配对码' : '生成配对码'} loading={busy} disabled={busy} onClick={generate}>{pairing ? '重新生成配对码' : '生成配对码'}</Button>
        {pairing && <div className="zotero-device-code"><strong>一次性配对码</strong>{remaining > 0 ? <><PairCode key={pairing.pairing_id} code={pairing.code} /><span role="status">{Math.floor(remaining / 60)} 分 {remaining % 60} 秒后过期</span></> : <span role="status">配对码已过期。若已完成配对，可继续检测连接；否则重新生成。</span>}<p>执行配对命令后，在客户端提示时输入此码。请勿将配对码发给他人。</p></div>}
      </section>
      {commands.error && <Alert type="warning" role="alert" title={commands.error} />}
      {pairing && !commands.error && <><Command key={'pair-' + pairing.pairing_id + shell} label="配对命令" value={commands.pair} /><Command key={'run-' + pairing.pairing_id + shell} label="启动连接程序" value={commands.run} /><p>首次只需配对一次。日常使用仍在同一个客户端文件夹中执行“启动连接程序”，保持窗口和 Zotero 打开；关闭窗口后此电脑离线。</p></>}
    </div>}
    {step === 2 && <div className="zotero-device-body">
      {connected ? <><Alert type="success" title="这台电脑已连接" /><p>已验证 {name} 的 Zotero 可以读取。可返回文献库，选择此连接浏览并导入文献。</p><p>日常使用时保持 Zotero 和连接程序运行；无需重新生成配对码。</p></> : <><h4>检查这台电脑是否准备好</h4><p>请确认客户端已完成配对，且“启动连接程序”命令正在运行。</p>{pairing && !commands.error && <Command label="启动连接程序" value={commands.run} />}<Button type="primary" aria-label="检测本机连接" loading={busy} disabled={busy} onClick={verify}>检测本机连接</Button><p>检测只验证本次配对的电脑，不会导入文献。</p></>}
    </div>}
    <footer className="zotero-device-footer"><Button onClick={cancel}>取消连接</Button>{step > 0 && !connected && <Button disabled={busy} onClick={back}>{step === 2 ? '返回配对步骤' : '返回准备步骤'}</Button>}
      {step === 0 && <Button type="primary" disabled={!valid} onClick={() => setStep(1)}>下一步：配对电脑</Button>}
      {step === 1 && <Button type="primary" disabled={!pairing || busy} onClick={() => { setStep(2); setError('') }}>下一步：检测连接</Button>}
      {connected && <Button type="primary" onClick={() => onConnected(connected)}>完成连接</Button>}
    </footer>
  </section>
}
