import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Input, Modal, Select } from 'antd'
import { toolsApi, toolError, type ToolConnection, type ZoteroItem, type NotePreview } from '../api/tools'

export function ZoteroReportSave({ text }: { text: string }) {
  const [open, setOpen] = useState(false), [connections, setConnections] = useState<ToolConnection[]>([])
  const [connection, setConnection] = useState(''), [query, setQuery] = useState(''), [items, setItems] = useState<ZoteroItem[]>([]), [item, setItem] = useState('')
  const [preview, setPreview] = useState<NotePreview | null>(null), [error, setError] = useState(''), [notice, setNotice] = useState(''), [busy, setBusy] = useState(false)
  const lock = useRef(false)
  useEffect(() => {
    if (!open) return
    let active = true
    toolsApi.connections().then(value => { if (active) setConnections(value.items.filter(c => c.enabled && c.backend === 'web' && c.write_enabled)) }).catch(e => { if (active) setError(toolError(e)) })
    return () => { active = false }
  }, [open])
  async function run(action: () => Promise<void>) {
    if (lock.current) return
    lock.current = true; setBusy(true); setError('')
    try { await action() } catch (e) { setError(toolError(e)) } finally { lock.current = false; setBusy(false) }
  }
  return <><Button type="text" size="small" onClick={() => { setOpen(true); setPreview(null); setError(''); setNotice(''); setConnection(''); setItems([]); setItem('') }}>保存笔记到 Zotero 云端库</Button>
    <Modal open={open} title={preview ? '确认写回 Zotero' : '保存报告笔记'} footer={null} closable={!busy} maskClosable={!busy} onCancel={() => { if (!busy) setOpen(false) }}>
      <div className="zotero-tools">{error && <Alert type="error" title={error} role="alert" />}{notice && <p role="status">{notice}</p>}
        {preview ? <><p>目标：{preview.title} · {preview.library_type === 'groups' ? '群组库' : '个人库'} {preview.library_id}</p><pre style={{ maxHeight: 350, overflow: 'auto', whiteSpace: 'pre-wrap' }}>{preview.text}</pre>
          <p>将在该条目下创建新笔记，Zotero 同步后可见。</p><Button type="primary" disabled={!!notice} loading={busy} onClick={() => void run(async () => { await toolsApi.confirmNote(preview.id); setNotice('报告笔记已保存。') })}>确认保存到 Zotero 云端库</Button><Button disabled={busy} onClick={() => setPreview(null)}>返回</Button></> : <>
          {!connections.length && <p>请先在“技能管理 → 连接中心 → 其他连接方式 → 管理现有连接”为云端连接启用报告写回，密钥需具备写入权限。</p>}
          <Select virtual={false} aria-label="报告写回连接" placeholder="选择云端写回连接" value={connection || undefined} disabled={busy} options={connections.map(c => ({ value: c.id, label: c.name }))} onChange={v => { setConnection(v); setItems([]); setItem('') }} />
          <Input aria-label="写回目标检索" placeholder="查找目标文献" value={query} onChange={e => setQuery(e.target.value)} maxLength={300} disabled={busy} />
          <Button disabled={!connection || busy} onClick={() => void run(async () => { const result = await toolsApi.items(connection, { q: query, tag: '', collection: '', start: 0 }); setItems(result.items.filter(i => !['attachment', 'note', 'annotation'].includes(i.item_type))); setItem('') })}>查找目标</Button>
          <Select virtual={false} aria-label="报告写回条目" placeholder="选择目标条目" disabled={busy} value={item || undefined} onChange={setItem} options={items.map(i => ({ value: i.key, label: i.title }))} />
          <Button type="primary" disabled={!item || busy} onClick={() => void run(async () => setPreview(await toolsApi.previewNote(connection, item, text)))}>预览报告笔记</Button>
        </>}
      </div>
    </Modal></>
}
