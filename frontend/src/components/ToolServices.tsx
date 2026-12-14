import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Popconfirm, Tag } from 'antd'
import { toolsApi, toolError, type ToolConnection } from '../api/tools'
import { BridgeManager } from './BridgeManager'
import { ZoteroConnectionSetup } from './ZoteroConnectionSetup'
import './ZoteroTools.css'
import './ZoteroConnectionWizard.css'

const health: Record<string, string> = { unchecked: '未测试', connected: '连接正常', unavailable: '连接不可用' }
export function ToolServices({ advancedOnly = false }: { advancedOnly?: boolean }) {
  const [connections, setConnections] = useState<ToolConnection[]>([])
  const [admin, setAdmin] = useState(false), [localAllowed, setLocalAllowed] = useState(false)
  const [enabled, setEnabled] = useState(false), [ready, setReady] = useState(false)
  const [error, setError] = useState(''), [busy, setBusy] = useState(false), [adding, setAdding] = useState(false)
  const [mode, setMode] = useState<'local' | 'web' | 'bridge' | null>(null)
  const [notice, setNotice] = useState('')
  const lock = useRef(false), alive = useRef(true)
  async function refresh(signal?: AbortSignal) {
    const [catalog, list] = await Promise.all([toolsApi.catalog(signal), toolsApi.connections(signal)])
    if (!alive.current || signal?.aborted) return
    setAdmin(catalog.can_manage === true); setLocalAllowed(list.can_manage_local === true)
    setEnabled(catalog.items.find(x => x.id === 'zotero')?.enabled ?? false)
    setConnections(list.items); setReady(true)
  }
  useEffect(() => {
    alive.current = true
    const controller = new AbortController()
    void refresh(controller.signal).catch(e => { if (!controller.signal.aborted) setError(toolError(e)) })
    return () => { alive.current = false; controller.abort() }
  }, [])
  async function run(action: () => Promise<unknown>) {
    if (lock.current) return
    lock.current = true; setBusy(true); setError(''); setNotice('')
    try { await action(); await refresh() } catch (e) { if (alive.current) setError(toolError(e)); await refresh().catch(() => {}) }
    finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  function close() { setAdding(false); setMode(null); void run(async () => {}) }
  return <section className="zotero-tools" aria-label="工具服务" aria-busy={busy}>
    <header className="zotero-heading"><div><h2>Zotero <Tag color="blue">默认只读</Tag></h2><p>{advancedOnly ? '管理云端、后台主机与已有连接。' : '先确认文献在哪里，再按向导连接。'}</p></div>{ready && <Tag>{enabled ? '服务允许使用' : '服务已停用'}</Tag>}</header>
    {error && <Alert type="error" title={error} role="alert" />}{notice && <Alert type="success" title={notice} role="status" />}
    {!adding && <div className="zotero-actions"><Button type="primary" disabled={!ready || busy || !enabled} onClick={() => setAdding(true)}>添加连接</Button>
      {admin && <Popconfirm title={enabled ? '停用所有账号的 Zotero 服务？' : '启用 Zotero 服务？'} onConfirm={() => run(() => toolsApi.serviceState(!enabled))} okText="确认" cancelText="取消"><Button disabled={busy}>{enabled ? '全局停用' : '全局启用'}</Button></Popconfirm>}
      <Button disabled={busy} onClick={() => void run(async () => {})}>刷新</Button></div>}
    {!enabled && ready && <Alert type="info" title={admin ? 'Zotero 服务已停用，请先启用服务。' : 'Zotero 服务已由管理员停用。'} />}
    {adding && !mode && <section className="zotero-source-choice" aria-label="选择 Zotero 数据位置"><header className="zotero-wizard-heading"><div><span className="zotero-eyebrow">{advancedOnly ? '高级配置' : '连接向导'}</span><h3>{advancedOnly ? '添加云端或后台主机来源' : '你的文献在哪里？'}</h3></div><Button onClick={close} aria-label="取消向导">取消</Button></header>
      {!advancedOnly && <button className="zotero-location-card is-recommended" aria-label="连接我的电脑" onClick={() => setMode('bridge')}><span className="zotero-location-number">01</span><div><strong>我的电脑 <Tag color="blue">推荐</Tag></strong><p>正在使用的电脑或另一台个人电脑上的 Zotero。</p><span>下载并双击连接助手，确认后自动连接；无需 Python 或命令行。</span></div><span aria-hidden="true">→</span></button>}
      <button className="zotero-location-card" aria-label="连接 Zotero 云端" onClick={() => setMode('web')}><span className="zotero-location-number">02</span><div><strong>Zotero 云端</strong><p>已同步至 Zotero 账号的在线资料。</p><span>使用专用 API 密钥；无需保持电脑上的 Zotero 运行。</span></div><span aria-hidden="true">→</span></button>
      {localAllowed && <button className="zotero-location-card" aria-label="连接网站服务器" onClick={() => setMode('local')}><span className="zotero-location-number">03</span><div><strong>网站服务器 <Tag>管理员</Tag></strong><p>运行网站后台的电脑上的 Zotero。</p><span>读取网站服务器；换电脑访问网页不会改变数据位置。</span></div><span aria-hidden="true">→</span></button>}
      <p className="zotero-import-note">已经导入网站文献库的原件和索引，换电脑登录同一账号后可继续使用。</p></section>}
    {adding && mode && <><button className="zotero-back-link" onClick={() => setMode(null)}>← 重新选择文献位置</button>{mode === 'bridge' ? <BridgeManager setup onCancel={close} onConnected={() => { close(); setNotice('我的电脑已连接，可在文献知识库中选择此连接。') }} /> : <ZoteroConnectionSetup key={mode} backend={mode} onCancel={close} onComplete={close} />}</>}
    {!adding && <>{ready && !connections.length && <div className="zotero-empty"><h3>还没有连接 Zotero</h3><p>点击“添加连接”，按文献所在位置完成设置。</p></div>}
      {connections.map(connection => <article className="zotero-connection" key={connection.id}>
        <div className="zotero-heading"><strong>{connection.name}</strong><Tag color={connection.enabled && connection.status === 'connected' ? 'green' : undefined}>{!connection.enabled ? '已停用' : health[connection.status] ?? '未测试'}</Tag></div>
        <p>{connection.backend === 'local' ? '网站服务器上的 Zotero' : connection.backend === 'bridge' || connection.backend === 'connector' ? '已绑定电脑上的 Zotero' : 'Zotero 云端'} · {connection.library_type === 'groups' ? '群组库' : '个人库'} {connection.library_id}{connection.collection_key && ' · 分类 ' + connection.collection_key}</p>
        {(connection.backend === 'bridge' || connection.backend === 'connector') && <p>实时读取时，该电脑的 Zotero 和连接客户端需要同时运行。</p>}
        <div className="zotero-actions"><Button size="small" disabled={busy || !enabled || !connection.enabled} onClick={() => void run(async () => { await toolsApi.test(connection.id); if (alive.current) setNotice(`${connection.name}：连接成功`) })}>测试连接</Button>
          <Button size="small" disabled={busy} onClick={() => void run(() => toolsApi.enable(connection.id, !connection.enabled))}>{connection.enabled ? '停用连接' : '启用连接'}</Button>
          {connection.backend === 'web' && <Popconfirm title={connection.write_enabled ? '关闭报告写回？' : '启用报告笔记写回？'} description="需密钥具备写入权限。每次保存仍需预览确认。" okText="确认" cancelText="取消" onConfirm={() => run(() => toolsApi.writeAccess(connection.id, !connection.write_enabled))}><Button size="small" disabled={busy}>{connection.write_enabled ? '关闭报告写回' : '启用报告写回'}</Button></Popconfirm>}
          <Popconfirm title="移除此连接？" description="已导入网站文献库的文献会保留。" okText="移除" cancelText="取消" onConfirm={() => run(() => toolsApi.remove(connection.id))}><Button size="small" danger disabled={busy}>移除</Button></Popconfirm>
        </div></article>)}</>}
  </section>
}
