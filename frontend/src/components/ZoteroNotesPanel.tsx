import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Modal, Select } from 'antd'
import { toolsApi, toolError, type ZoteroNotes } from '../api/tools'
import { knowledgeApi, type KnowledgeDocument } from '../api/knowledge'

export function ZoteroNotesPanel({ connection, item, baseId, attachment = '', canManage = false, privateLibrary = false }: { connection: string; item: string; baseId: string; attachment?: string; canManage?: boolean; privateLibrary?: boolean }) {
  const [page, setPage] = useState<ZoteroNotes | null>(null), [start, setStart] = useState(0)
  const [documents, setDocuments] = useState<KnowledgeDocument[]>([]), [document, setDocument] = useState('')
  const [error, setError] = useState(''), [notice, setNotice] = useState(''), [confirm, setConfirm] = useState(false), [busy, setBusy] = useState(false)
  const alive = useRef(true), lock = useRef(false)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  useEffect(() => {
    let active = true
    toolsApi.notes(connection, attachment || item, start).then(value => { if (active) setPage(value) }).catch(e => { if (active) setError(toolError(e)) })
    if (baseId) knowledgeApi.listDocuments(baseId).then(value => { if (active) setDocuments(value.items.filter(d => d.enabled)) }).catch(e => { if (active) setError(toolError(e)) })
    return () => { active = false }
  }, [connection, item, baseId, attachment, start])
  async function publish() {
    if (lock.current) return
    lock.current = true; setBusy(true)
    try { await toolsApi.publishNotes(connection, item, document, start, attachment, page?.preview_sha256); if (alive.current) { setNotice('本页笔记快照已加入当前文献，可在选中该文献后由对话工具读取。'); setConfirm(false) } }
    catch (e) { if (alive.current) { setError(toolError(e)); setConfirm(false) } }
    finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  return <section className="zotero-tools"><h3>{attachment ? '附件批注' : '文献笔记'}</h3>
    {error && <Alert type="error" title={error} role="alert" />}{notice && <p role="status">{notice}</p>}
    <p>个人笔记与批注，不等同论文原文。</p>
    {page?.items.map(note => <article className="zotero-connection" key={note.key}><strong>{note.kind === 'annotation' ? '批注' : '个人笔记'}{note.page_label && ` · 第 ${note.page_label} 页`}</strong><p style={{ whiteSpace: 'pre-wrap' }}>{note.text}</p>{note.comment && <p>批注评论：{note.comment}</p>}</article>)}
    {page && !page.items.length && <p>本页没有笔记或批注</p>}
    {page && <div className="zotero-actions"><Button size="small" disabled={busy || !start} onClick={() => { setPage(null); setError(''); setStart(x => x - 25) }}>上一页笔记</Button><Button size="small" disabled={busy || start + 25 >= page.total} onClick={() => { setPage(null); setError(''); setStart(x => x + 25) }}>下一页笔记</Button></div>}
    {canManage && <><Select virtual={false} aria-label="笔记关联文献" placeholder="选择已从此条目导入的文献" value={document || undefined} onChange={setDocument} options={documents.map(d => ({ value: d.id, label: d.title || d.filename }))} />
    <Button disabled={!document || !page?.items.length || busy} onClick={() => setConfirm(true)}>将本页笔记用于文献对话</Button></>}
    <Modal open={confirm} title="发布笔记快照" okText={privateLibrary ? "确认加入" : "确认共享"} cancelText="取消" confirmLoading={busy} cancelButtonProps={{ disabled: busy }} onCancel={() => { if (!busy) setConfirm(false) }} onOk={() => void publish()}><p>{privateLibrary ? '本页笔记与批注将加入仅自己可见的文献，可发送给所选模型。' : '本页笔记与批注将进入团队共享文献，可发送给所选模型。请确认不含私人内容。'}</p></Modal>
  </section>
}
