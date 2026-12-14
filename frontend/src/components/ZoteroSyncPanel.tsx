import { useRef, useState } from 'react'
import { Alert, Button, Popconfirm } from 'antd'
import { extensionsApi, type SyncChange } from '../api/toolExtensions'
import { toolError } from '../api/tools'
import type { KnowledgeAccepted } from '../api/knowledge'

export function ZoteroSyncPanel({ connection, baseId, onImported, onMetadataChanged }: { connection: string; baseId: string; onMetadataChanged?: () => void; onImported: (result: KnowledgeAccepted) => void }) {
  const [changes, setChanges] = useState<SyncChange[] | null>(null), [start, setStart] = useState(0), [total, setTotal] = useState(0)
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), lock = useRef(false)
  async function run(action: () => Promise<void>) {
    if (lock.current) return
    lock.current = true; setBusy(true); setError('')
    try { await action() } catch (e) { setError(toolError(e)) } finally { lock.current = false; setBusy(false) }
  }
  async function check(offset: number) {
    const value = await extensionsApi.syncCheck(connection, baseId, offset)
    if (value.items.some(row => row.status === 'metadata_updated')) onMetadataChanged?.()
    setChanges(value.items); setTotal(value.total); setStart(value.start)
  }
  return <section className="zotero-tools"><div className="zotero-actions"><Button disabled={busy} onClick={() => void run(() => check(0))}>检查已导入文献更新</Button></div>
    {error && <Alert type="error" title={error} role="alert" />}
    {changes && <><p>仅检查已从此连接导入当前库的附件。应用更新会保留旧文献快照。</p>{!changes.length && <p>尚未从此连接导入文献</p>}
      {changes.map(change => <article className="zotero-connection" key={change.attachment_key}><strong>{change.title}</strong><p>{change.status === 'changed' ? `版本 ${change.old_version} → ${change.remote_version}` : change.status === 'metadata_updated' ? '书目信息已更新' : change.status === 'unchanged' ? '已是最新版本' : change.message || '来源暂不可用'}</p>
        {change.plan_id && <Popconfirm title="拉取此附件的新版本并解析？" description="新材料保留在当前库的可见范围内，旧材料继续保留。" okText="应用更新" cancelText="取消" onConfirm={() => run(async () => { const result = await extensionsApi.syncApply(connection, change.plan_id!); onImported(result); setChanges(rows => rows?.map(row => row.attachment_key === change.attachment_key ? { ...row, status: 'unchanged', plan_id: undefined } : row) ?? null) })}><Button size="small" disabled={busy}>应用更新</Button></Popconfirm>}
      </article>)}
      <div className="zotero-actions"><Button size="small" disabled={busy || !start} onClick={() => void run(() => check(Math.max(0, start - 10)))}>上一页更新</Button><span>{total} 个附件</span><Button size="small" disabled={busy || start + 10 >= total} onClick={() => void run(() => check(start + 10))}>下一页更新</Button></div>
    </>}
  </section>
}
