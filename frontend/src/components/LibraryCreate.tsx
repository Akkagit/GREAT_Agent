import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Input, Tag } from 'antd'
import { ApiError } from '../api/client'
import { knowledgeApi, type CreationSession, type KnowledgeBase, type LibrarySource } from '../api/knowledge'
import { toolsApi, toolError, type SelectedAttachment } from '../api/tools'
import { LibrarySourcePicker } from './LibrarySourcePicker'
import './LibraryCreate.css'

interface Entry {
  id: string
  name: string
  file?: File
  attachment?: SelectedAttachment
  state: 'pending' | 'receiving' | 'ready' | 'failed'
  error?: string
}

export function LibraryCreate({ visibility, onCancel, onCreated, surface = 'workspace', initialName = '' }: {
  surface?: 'workspace' | 'drawer'; visibility: 'private' | 'shared'; initialName?: string
  onCancel: () => void; onCreated: (base: KnowledgeBase) => void
}) {
  const [name, setName] = useState(initialName)
  const [source, setSource] = useState<LibrarySource>('local_files')
  const [entries, setEntries] = useState<Entry[]>([])
  const [busy, setBusy] = useState(false)
  const [locked, setLocked] = useState(false)
  const [error, setError] = useState('')
  const pointerKey = 'great:library-creation:' + surface + ':' + visibility
  const createdCallback = useRef(onCreated)
  createdCallback.current = onCreated
  const [recovering, setRecovering] = useState(false)
  const [recoveryAttempt, setRecoveryAttempt] = useState(0)
  const [recoveryError, setRecoveryError] = useState('')
  const request = useRef(crypto.randomUUID())
  const commit = useRef(crypto.randomUUID())
  const session = useRef<CreationSession | null>(null)
  const operating = useRef(false)
  const receiving = useRef<AbortController | null>(null)
  const cancelAfterReceive = useRef(false)
  const [canStop, setCanStop] = useState(false)
  const alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false; receiving.current?.abort() } }, [])
  const [commitPending, setCommitPending] = useState(false)
  const fileInput = useRef<HTMLInputElement>(null)
  // Validate ownership before showing persisted selections. File bytes stay out of browser storage.
  useEffect(() => {
    let active = true
    async function recover() {
      let pointer: { id: string; commit: typeof commit.current; entries?: Pick<Entry, 'id' | 'name' | 'attachment'>[]; attachments?: Record<string, SelectedAttachment> }
      try { pointer = JSON.parse(sessionStorage.getItem(pointerKey) || 'null') } catch { return }
      if (!pointer?.id || !pointer.commit) return
      setRecovering(true); setRecoveryError('')
      try {
        const snapshot = await knowledgeApi.creation(pointer.id)
        if (!active) return
        if (snapshot.status === 'committed') {
          const receipt = await knowledgeApi.commitCreation(pointer.id, pointer.commit)
          if (active) { sessionStorage.removeItem(pointerKey); createdCallback.current(receipt.base) }
        } else if (snapshot.status === 'open' && snapshot.visibility === visibility && snapshot.name && snapshot.source_type) {
          commit.current = pointer.commit; session.current = snapshot
          setName(snapshot.name); setSource(snapshot.source_type); setLocked(true)
          const expected = new Map((pointer.entries ?? []).map(row => [row.id, row]))
          const received = snapshot.items.map(item => {
            const selection = expected.get(item.request_id)
            expected.delete(item.request_id)
            return { id: item.request_id, name: selection?.name ?? item.filename, state: item.status, error: item.error, attachment: selection?.attachment ?? pointer.attachments?.[item.request_id] }
          })
          setEntries([...received, ...Array.from(expected.values(), row => ({ ...row, state: 'failed' as const, error: row.attachment ? '接收中断，请重试。' : '接收中断，请重新选择此文件。' }))])
        } else sessionStorage.removeItem(pointerKey)
      } catch (e) {
        if (active && e instanceof ApiError && (e.status === 403 || e.status === 404 || e.status === 410)) sessionStorage.removeItem(pointerKey)
        else if (active) setRecoveryError(toolError(e))
      } finally { if (active) setRecovering(false) }
    }
    void recover()
    return () => { active = false }
  }, [pointerKey, visibility, recoveryAttempt])
  function rememberSelection(snapshot: CreationSession, selection: Entry[]) {
    const manifest = selection.map(({ id, name, attachment }) => ({ id, name, attachment }))
    try { sessionStorage.setItem(pointerKey, JSON.stringify({ id: snapshot.id, commit: commit.current, entries: manifest })) } catch { /* In-page retries remain available. */ }
  }
  useEffect(() => {
    if (session.current && locked) rememberSelection(session.current, entries)
    // The session and its key remain stable until this form closes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [entries, locked])
  function forget() { try { sessionStorage.removeItem(pointerKey) } catch { /* Storage may be disabled. */ } }
  function localFiles(files: File[]) {
    const pdfs = files.filter(file => /\.pdf$/i.test(file.name))
    setError(pdfs.length === files.length ? '' : '请选择 PDF 文件。')
    setEntries(current => [...current, ...pdfs.map(file => ({ id: crypto.randomUUID(), name: file.name, file, state: 'pending' as const }))])
  }
  function update(id: string, changes: Partial<Entry>) {
    setEntries(current => current.map(entry => entry.id === id ? { ...entry, ...changes } : entry))
  }
  async function operate(work: () => Promise<void>) {
    if (operating.current) return
    operating.current = true
    setBusy(true); setError('')
    try {
      await work()
      if (cancelAfterReceive.current && alive.current) await cancel()
    } catch (e) { if (alive.current) setError(toolError(e)) }
    finally { operating.current = false; cancelAfterReceive.current = false; setBusy(false) }
  }
  async function start() {
    setLocked(true)
    try { session.current ??= await knowledgeApi.startCreation(name.trim(), visibility, source, request.current) }
    catch (e) {
      if (e instanceof ApiError && e.status >= 400 && e.status < 500) { setLocked(false); request.current = crypto.randomUUID() }
      throw e
    }
    rememberSelection(session.current, entries)
    return session.current
  }
  async function stage(entry: Entry, id: string) {
    const controller = new AbortController()
    receiving.current = controller; setCanStop(true)
    update(entry.id, { state: 'receiving', error: undefined })
    try {
      if (!entry.file && !entry.attachment) throw new Error('请移除此条目并重新选择文件。')
      const result = entry.file ? await knowledgeApi.stageFile(id, entry.id, entry.file, controller.signal)
        : await toolsApi.stageAttachment(id, entry.id, entry.attachment!, controller.signal)
      session.current = result
      const stored = result.items.find(item => item.request_id === entry.id)
      if (stored?.status !== 'ready') throw new Error(stored?.error || '文件未接收。')
      update(entry.id, { state: 'ready' })
      return true
    } catch (e) {
      update(entry.id, { state: 'failed', error: toolError(e) })
      return false
    } finally { receiving.current = null; setCanStop(false) }
  }
  const readyRequestIds = entries.filter(entry => entry.state === 'ready').map(entry => entry.id)
  const hasFailed = entries.some(entry => entry.state === 'failed')
  const createLabel = visibility === 'shared' ? '创建共享草稿' : '创建文献库'
  const partialCreation = hasFailed && readyRequestIds.length > 0
  const actionLabel = partialCreation ? `仅用 ${readyRequestIds.length} 份${createLabel}` : createLabel

  async function create() {
    if (hasFailed && readyRequestIds.length === 0) return
    const { id } = await start()

    // 首次接收仍逐份检查，有失败时由用户确认是否仅提交已接收的文件。
    if (!hasFailed) {
      let allReady = true
      for (const entry of entries) {
        if (!alive.current || cancelAfterReceive.current) return
        if (entry.state !== 'ready' && !await stage(entry, id)) allReady = false
      }
      if (!allReady) return
    }
    if (!alive.current || cancelAfterReceive.current) return

    setCommitPending(true)
    try {
      const result = hasFailed
        ? await knowledgeApi.commitCreation(id, commit.current, readyRequestIds)
        : await knowledgeApi.commitCreation(id, commit.current)
      if (alive.current) { forget(); onCreated(result.base) }
    } catch (e) {
      if (e instanceof ApiError && e.status < 500) setCommitPending(false)
      throw e
    }
  }
  async function remove(entry: Entry) {
    if (session.current) {
      const snapshot = await knowledgeApi.creation(session.current.id)
      const item = snapshot.items.find(item => item.request_id === entry.id)
      if (item) session.current = await knowledgeApi.removeItem(snapshot.id, item.id)
    }
    setEntries(current => current.filter(row => row.id !== entry.id))
  }
  async function cancel() {
    if (locked || session.current) {
      const draft = await start()
      let snapshot: CreationSession
      try { snapshot = await knowledgeApi.creation(draft.id) } catch (e) {
        if (e instanceof ApiError && [403, 404, 410].includes(e.status)) { forget(); if (alive.current) onCancel(); return }
        throw e
      }
      if (snapshot.status === 'committed') {
        const result = await knowledgeApi.commitCreation(draft.id, commit.current)
        if (alive.current) { forget(); onCreated(result.base) }
        return
      }
      if (snapshot.status === 'open') await knowledgeApi.cancelCreation(draft.id)
    }
    if (alive.current) { forget(); onCancel() }
  }
  function choose(attachment: SelectedAttachment, filename: string) {
    setEntries(current => current.some(entry => entry.attachment?.connection === attachment.connection && entry.attachment?.attachment_key === attachment.attachment_key)
      ? current : [...current, { id: crypto.randomUUID(), name: filename, attachment, state: 'pending' }])
  }
  if (recovering || recoveryError) return <section className="library-create" aria-label="恢复创建会话">{recoveryError ? <Alert type="error" title={recoveryError} action={<Button onClick={() => setRecoveryAttempt(count => count + 1)}>重新读取草稿</Button>} /> : <p role="status">正在恢复创建会话…</p>}<Button onClick={onCancel}>返回</Button></section>
  return <section className="library-create" aria-label="文献库创建表单"><div className="library-create-inner">
    <header><h2>{visibility === 'shared' ? '新建共享文献库' : '新建文献库'}</h2><Tag>{visibility === 'shared' ? '发布后所有用户可见' : '仅自己可见'}</Tag></header>
    <label className="library-field">文献库名称<Input aria-label="文献库名称" placeholder="输入文献库名称" maxLength={200} disabled={locked} value={name} onChange={e => setName(e.target.value)} /></label>
    <fieldset className="library-sources" disabled={locked}><legend>文献来源</legend>{(['local_files', 'zotero_snapshot'] as const).map(key =>
      <label key={key} className={source === key ? 'chosen' : ''}>{key === 'local_files' ? '本地文件' : '本地 Zotero'}<input type="radio" name="library-source" checked={source === key} onChange={() => { setSource(key); setEntries([]); setError('') }} /></label>)}</fieldset>
    {source === 'local_files' ? <div className="library-drop" onDragOver={e => e.preventDefault()} onDrop={e => { e.preventDefault(); if (!busy && !commitPending) localFiles(Array.from(e.dataTransfer.files)) }}>
      <span aria-hidden="true">⇧</span><p>拖入 PDF 文件</p><Button disabled={busy || commitPending} onClick={() => fileInput.current?.click()}>选择本地文件</Button>
      <input ref={fileInput} hidden type="file" multiple accept=".pdf,application/pdf" aria-label="选择本地文件" disabled={busy || commitPending} onChange={e => { localFiles(Array.from(e.target.files ?? [])); e.target.value = '' }} />
    </div> : <LibrarySourcePicker onChoose={choose} disabled={busy || commitPending} />}
    {entries.length > 0 && <ul className="library-stage-list" aria-label="已选文件"><li><strong>已选 {entries.length} 份 PDF</strong></li>{entries.map(entry => <li key={entry.id}><div>{entry.name}<small>{entry.error ?? ({ pending: '待接收', receiving: '正在接收', ready: '已接收', failed: '接收失败' })[entry.state]}</small></div>
      {entry.state === 'failed' && !entry.file && !entry.attachment && source === 'local_files' && <label>重新选择 PDF<input aria-label={'重新选择 ' + entry.name} type="file" accept=".pdf" onChange={e => {
        const file = e.target.files?.[0]
        if (file?.name === entry.name) update(entry.id, { file, error: undefined })
        else setError('请选择同名文件，或移除后重新添加。')
      }} /></label>}
      {entry.state === 'failed' && (entry.file || entry.attachment) && <Button disabled={busy || commitPending} size="small" aria-label={'重试 ' + entry.name} onClick={() => void operate(async () => { await stage(entry, (await start()).id) })}>重试</Button>}
      <Button size="small" disabled={busy || commitPending} aria-label={'移除 ' + entry.name} onClick={() => void operate(() => remove(entry))}>移除</Button></li>)}</ul>}
    {partialCreation && (
      <Alert
        type="warning"
        title={`已接收 ${readyRequestIds.length} 份，还有 ${entries.length - readyRequestIds.length} 份暂未接收。可先建库，之后在「管理文献」中补导。`}
      />
    )}
    {error && <Alert type="error" title={error} role="alert" />}
    <footer>
      <Button aria-label="取消" disabled={busy && !canStop} onClick={() => {
        if (receiving.current) {
          cancelAfterReceive.current = true
          setCanStop(false)
          receiving.current.abort()
        } else void operate(cancel)
      }}>取消</Button>
      <Button
        type="primary"
        aria-label={actionLabel}
        loading={busy}
        disabled={busy || !name.trim() || !entries.length || (hasFailed && !readyRequestIds.length)}
        onClick={() => void operate(create)}
      >
        {actionLabel}
      </Button>
    </footer>
  </div></section>
}
