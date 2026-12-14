import { useEffect, useRef, useState } from 'react'
import { Alert, Button } from 'antd'
import { browserConfig } from '../api/client'
import './ZoteroSimpleConnect.css'

const root = `${browserConfig.apiBaseUrl}/tool-bridge`
interface Pairing { pairing_id: string; code: string; expires_at: number; expires_in: number }
interface PairStatus { status: 'pending' | 'paired' | 'expired'; connection_id?: string; online?: boolean; revoked?: boolean; enabled?: boolean }
interface Props { onCancel: () => void; onConnected: (id: string) => void; onManual: () => void }
async function read<T>(path: string, signal: AbortSignal, body?: unknown): Promise<T> {
  const response = await fetch(root + path, { signal, cache: 'no-store', ...(body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }) })
  const value = await response.json().catch(() => null)
  if (!response.ok) throw new Error(value?.error?.message ?? (typeof value?.detail === 'string' ? value.detail : '连接请求失败，请重试。'))
  return value as T
}

export function ZoteroSimpleConnect({ onCancel, onConnected, onManual }: Props) {
  const [available, setAvailable] = useState(false), [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false), [waiting, setWaiting] = useState(false)
  const [error, setError] = useState(''), [connected, setConnected] = useState('')
  const [downloaded, setDownloaded] = useState(false), [attempted, setAttempted] = useState(false)
  const pairing = useRef<Pairing | null>(null), alive = useRef(true), lock = useRef(false)
  const downloadController = useRef<AbortController | null>(null), pollController = useRef<AbortController | null>(null)
  useEffect(() => {
    alive.current = true
    const controller = new AbortController()
    void read<{ available: boolean }>('/client/windows/status', controller.signal).then(value => {
      if (!controller.signal.aborted) setAvailable(value.available === true)
    }).catch(e => { if (!controller.signal.aborted) setError(e instanceof Error ? e.message : '暂时无法读取助手状态。') })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => { alive.current = false; controller.abort(); downloadController.current?.abort(); pollController.current?.abort() }
  }, [])
  function stop(action: () => void) { alive.current = false; downloadController.current?.abort(); pollController.current?.abort(); action() }
  async function download() {
    if (lock.current || !available || !alive.current) return
    lock.current = true; pollController.current?.abort(); setBusy(true); setError(''); setAttempted(true); setWaiting(false)
    const controller = new AbortController(); downloadController.current = controller
    const current = () => alive.current && !controller.signal.aborted
    try {
      if (!pairing.current || Date.now() / 1000 >= pairing.current.expires_at) {
        const value = await read<Pairing>('/pairings', controller.signal, { name: '我的电脑', library_type: 'users', library_id: '0', collection_key: '' })
        if (!current()) return
        if (!value.pairing_id || !value.code) throw new Error('无法创建连接，请稍后重试。')
        pairing.current = { ...value, expires_at: value.expires_at ?? Date.now() / 1000 + value.expires_in }
      }
      const response = await fetch(root + '/client/windows', { method: 'POST', signal: controller.signal, cache: 'no-store',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ pairing_id: pairing.current.pairing_id, code: pairing.current.code }) })
      if (!response.ok) {
        const value = await response.json().catch(() => null)
        if (!current()) return
        if (response.status === 409) { setDownloaded(true); setWaiting(true); return }
        if (response.status === 404 || response.status === 410) pairing.current = null
        throw new Error(value?.error?.message ?? (typeof value?.detail === 'string' ? value.detail : '连接包下载失败，请重试。'))
      }
      if (!response.headers.get('content-type')?.toLowerCase().startsWith('application/zip')) throw new Error('连接包格式不正确，请稍后重试。')
      const blob = await response.blob()
      if (!current()) return
      const url = URL.createObjectURL(blob), link = document.createElement('a')
      link.href = url; link.download = 'GREAT-Zotero-Connector.zip'; document.body.appendChild(link)
      try { link.click() } finally { link.remove(); window.setTimeout(() => URL.revokeObjectURL(url), 1000) }
      setDownloaded(true); setWaiting(true)
    } catch (e) { if (current()) setError(e instanceof Error ? e.message : '下载失败，请重试。') }
    finally { lock.current = false; if (current()) setBusy(false) }
  }
  useEffect(() => {
    if (!waiting || !pairing.current) return
    const attempt = pairing.current, controller = new AbortController(); pollController.current = controller
    let timer: number | undefined
    const current = () => alive.current && !controller.signal.aborted
    async function check() {
      try {
        const status = await read<PairStatus>('/pairings/' + encodeURIComponent(attempt.pairing_id), controller.signal)
        if (!current()) return
        if (status.status === 'expired') { pairing.current = null; setWaiting(false); setError('连接包已过期，请重新下载后打开。'); return }
        if (status.status === 'paired' && status.connection_id) {
          if (status.revoked || status.enabled === false) { pairing.current = null; setWaiting(false); setError('此电脑连接已停用，请重新连接。'); return }
          if (status.online) {
            const response = await fetch(`${browserConfig.apiBaseUrl}/tool-services/zotero/connections/${encodeURIComponent(status.connection_id)}/test`, { method: 'POST', signal: controller.signal, cache: 'no-store' })
            const value = await response.json().catch(() => null)
            if (!current()) return
            if (!response.ok || value?.status !== 'connected') throw new Error(value?.error?.message ?? (typeof value?.detail === 'string' ? value.detail : '电脑已配对，正在等待助手读到 Zotero。请查看助手窗口。'))
            setError(''); setConnected(status.connection_id); setWaiting(false); return
          }
        }
        setError('')
      } catch (e) { if (current()) setError(e instanceof Error ? e.message : '正在等待电脑连接…') }
      if (current()) timer = window.setTimeout(() => void check(), 3000)
    }
    void check()
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [waiting])
  return <section className="zotero-simple" aria-label="简易 Zotero 连接">
    <header><span className="zotero-eyebrow">Windows 连接助手</span><h3>连接这台电脑的 Zotero</h3><p>下载后双击，确认一次。助手会查找文献目录并自动完成连接。</p></header>
    <ol className="zotero-simple-steps"><li><span>1</span><div><strong>下载并解压连接包</strong><p>助手已包含运行环境，无需安装 Python。</p></div></li><li><span>2</span><div><strong>双击 GREAT-Zotero-Connector.exe</strong><p>保留连接包中的配置文件，和助手放在同一文件夹。</p></div></li><li><span>3</span><div><strong>在助手中确认连接</strong><p>确认找到的 Zotero 目录；本页会自动显示结果。</p></div></li></ol>
    {connected ? <><Alert type="success" title="这台电脑已连接" /><p>以后双击助手即可恢复连接。使用本机 Zotero 时，让助手窗口保持运行。</p><footer><Button onClick={() => stop(onCancel)}>关闭</Button><Button type="primary" onClick={() => stop(() => onConnected(connected))}>完成连接</Button></footer></>
      : <>{!loading && !available && !error && <Alert type="info" title="Windows 连接助手暂未准备好，请稍后刷新。" />}
        {error && <Alert type="warning" role="alert" title={error} />}
        {waiting && <div className="zotero-simple-wait" role="status"><span className="zotero-wait-dot" /><div><strong>正在等待助手连接…</strong><p>请解压刚下载的连接包，双击助手并确认。无需再点检测。</p></div></div>}
        <footer><Button onClick={() => stop(onCancel)}>取消连接</Button><Button type="primary" aria-label={attempted ? '重新下载连接包' : '下载连接包'} disabled={!available || loading || busy} onClick={() => void download()}>{busy ? '正在准备连接包…' : attempted ? '重新下载连接包' : '下载连接包'}</Button></footer>
        {downloaded && <p className="zotero-field-note">连接包中的配对授权五分钟有效；过期可重新下载。首次成功后不用重复下载或配对。</p>}</>}
    <p className="zotero-simple-existing">已有助手？直接双击原来的助手即可恢复。已导入网站的文献随时可用。</p>
    <button className="zotero-back-link" onClick={() => stop(onManual)}>手动连接（高级）</button>
  </section>
}
