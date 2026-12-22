import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Input, Modal, Select, Spin } from 'antd'
import { toolsApi, toolError, nextAttachmentStart, type SelectedAttachment, type ToolConnection, type ZoteroItem, type ZoteroCollection, type Page } from '../api/tools'
import type { KnowledgeAccepted, KnowledgeParserDefinition } from '../api/knowledge'
import './ZoteroTools.css'
import { LibraryCollections } from './LibrarySourcePicker'
import { ZoteroNotesPanel } from './ZoteroNotesPanel'
import { ZoteroSyncPanel } from './ZoteroSyncPanel'
import { connectorsApi, type SourceImportOperation } from '../api/connectors'

export function ZoteroBrowser({ baseId, onImported, parsers = [], onMetadataChanged, canManage = false, privateLibrary = false, initialConnectionId, sourceId }: {
  baseId: string; initialConnectionId?: string; sourceId?: string; onMetadataChanged?: () => void; canManage?: boolean; privateLibrary?: boolean; onImported: (value: KnowledgeAccepted) => void; parsers?: KnowledgeParserDefinition[]
}) {
  const [connections, setConnections] = useState<ToolConnection[]>([]), [connection, setConnection] = useState('')
  const [error, setError] = useState(''), [ready, setReady] = useState(false), [refresh, setRefresh] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    toolsApi.connections(controller.signal).then(value => {
      if (controller.signal.aborted) return
      const usable = value.items.filter(x => x.enabled && (x.backend !== 'local' || value.can_manage_local) && (!initialConnectionId || x.id === initialConnectionId))
      setConnections(usable); setConnection(current => usable.some(x => x.id === current) ? current : usable[0]?.id ?? '')
      setReady(true); setError('')
    }).catch(e => { if (!controller.signal.aborted) { setConnections([]); setConnection(''); setError(toolError(e)); setReady(true) } })
    return () => controller.abort()
  }, [refresh, initialConnectionId])
  return <section className="zotero-browser" aria-label="Zotero 文献来源">
    <div className="zotero-actions"><Select aria-label="Zotero 连接" virtual={false} value={connection || undefined} placeholder="选择 Zotero 连接" onChange={setConnection} options={connections.map(x => ({ value: x.id, label: x.name }))} />
      <Button onClick={() => setRefresh(x => x + 1)}>刷新连接</Button></div>
    {error && <Alert type="error" title={error} role="alert" />}
    {!ready ? <Spin size="small" /> : !connections.length && <p>请先在右上角“技能管理 → 连接中心”中添加 Zotero 连接。</p>}
    {connection && <Library key={`${baseId}:${connection}:${refresh}`} connection={connection} sourceId={sourceId || connections.find(row => row.id === connection)?.source_id} device={connections.find(row => row.id === connection)} baseId={baseId} onMetadataChanged={onMetadataChanged} canManage={canManage} privateLibrary={privateLibrary} parsers={parsers} onImported={onImported} />}
  </section>
}

function Library({ connection, sourceId, baseId, parsers, onImported, privateLibrary, canManage, device, onMetadataChanged }: { connection: string; sourceId?: string; device?: ToolConnection; onMetadataChanged?: () => void; baseId: string; canManage: boolean; privateLibrary: boolean; parsers: KnowledgeParserDefinition[]; onImported: (value: KnowledgeAccepted) => void }) {
  const [discovery, setDiscovery] = useState(false)
  const [previousPages, setPreviousPages] = useState<number[]>([])
  const [previousItemPages, setPreviousItemPages] = useState<number[]>([])
  const [collections, setCollections] = useState<ZoteroCollection[]>([]), [collectionTotal, setCollectionTotal] = useState(0)
  const [collectionsLoading, setCollectionsLoading] = useState(false), collectionLock = useRef(false)
  const [collectionOffset, setCollectionOffset] = useState(0)
  const [collection, setCollection] = useState(''), [query, setQuery] = useState(''), [tag, setTag] = useState('')
  const [search, setSearch] = useState({ q: '', tag: '', collection: '', start: 0, revision: 0 })
  const [page, setPage] = useState<(Page<ZoteroItem> & { server_id?: string; total_known?: boolean; next_start?: number | null }) | null>(null), [loading, setLoading] = useState(true)
  const cursors = useRef(new Map<string, string>())
  const [importOperation, setImportOperation] = useState<SourceImportOperation | null>(null)
  const importRequest = useRef<{ signature: string; id: string } | null>(null)
  const [selected, setSelected] = useState(''), [attachmentStart, setAttachmentStart] = useState(0)
  const [attachmentRevision, setAttachmentRevision] = useState(0)
  const [noteTarget, setNoteTarget] = useState<string | null>(null)
  const [attachments, setAttachments] = useState<(Page<ZoteroItem> & { item: ZoteroItem; next_start?: number | null; server_id?: string }) | null>(null)
  const [error, setError] = useState(''), [collectionError, setCollectionError] = useState('')
  const [pending, setPending] = useState<{ item: ZoteroItem; pins: Pick<SelectedAttachment, 'expected_version' | 'expected_server_id'> } | null>(null), [busy, setBusy] = useState(false)
  const [parser, setParser] = useState('pdfplumber'), lock = useRef(false), alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  useEffect(() => {
    const controller = new AbortController()
    const reading = sourceId ? connectorsApi.browse<ZoteroCollection>(sourceId, 'collections', { start: 0 }, controller.signal).then(value => {
      if (value.next_cursor && value.next_start != null) cursors.current.set('collections:' + value.next_start, value.next_cursor)
      return { ...value, offset: value.next_start ?? value.start + value.scanned_count }
    }) : toolsApi.collections(connection, 0, controller.signal)
    reading.then(value => { if (!controller.signal.aborted) {
      const offset = 'offset' in value && typeof value.offset === 'number' ? value.offset : value.items.length
      setCollections(value.items); setCollectionOffset(offset)
      setCollectionTotal('next_start' in value ? value.next_start == null ? offset : offset + 1
        : value.total_known === true || !value.items.length ? value.total : Math.max(value.total, value.items.length + 1))
    } })
      .catch(e => { if (!controller.signal.aborted) setCollectionError(toolError(e)) })
    return () => controller.abort()
  }, [connection, sourceId])
  useEffect(() => {
    const controller = new AbortController()
    const binding = JSON.stringify([search.q, search.tag, search.collection])
    const reading = sourceId ? connectorsApi.browse<ZoteroItem>(sourceId, 'items', { query: search.q, tag: search.tag,
      collection: search.collection, start: search.start, cursor: search.start ? cursors.current.get(binding + ':' + search.start) : undefined }, controller.signal).then(value => {
        if (value.next_cursor && value.next_start != null) cursors.current.set(binding + ':' + value.next_start, value.next_cursor)
        return value
      }) : toolsApi.items(connection, search, controller.signal)
    reading.then(value => { if (!controller.signal.aborted) { setPage(value); setLoading(false) } })
      .catch(e => { if (!controller.signal.aborted) { setError(toolError(e)); setLoading(false) } })
    return () => controller.abort()
  }, [connection, sourceId, search])
  useEffect(() => {
    if (!selected) return
    const controller = new AbortController()
    const reading = sourceId ? connectorsApi.browse<ZoteroItem>(sourceId, 'attachments', { item_key: selected,
      start: attachmentStart, cursor: attachmentStart ? cursors.current.get(selected + ':' + attachmentStart) : undefined }, controller.signal).then(value => {
        if (value.next_cursor && value.next_start != null) cursors.current.set(selected + ':' + value.next_start, value.next_cursor)
        return value as typeof value & { item: ZoteroItem }
      }) : toolsApi.attachments(connection, selected, attachmentStart, controller.signal)
    reading.then(value => { if (controller.signal.aborted) return
      if (page?.server_id !== undefined && value.server_id !== undefined && page.server_id !== value.server_id) throw new Error('设备实例已变更，请刷新连接。')
      setAttachments(value) })
      .catch(e => { if (!controller.signal.aborted) setError(toolError(e)) })
    return () => controller.abort()
  }, [connection, sourceId, selected, attachmentStart, attachmentRevision, page?.server_id])
  function browse(start = 0) {
    setError(''); setPage(null); setAttachments(null); setSelected(''); setLoading(true)
    setSearch(current => ({ q: query.trim(), tag: tag.trim(), collection, start, revision: current.revision + 1 }))
  }
  async function moreCollections() {
    if (collectionLock.current) return
    collectionLock.current = true; setCollectionsLoading(true)
    try {
      const value = sourceId ? await connectorsApi.browse<ZoteroCollection>(sourceId, 'collections', {
        start: collectionOffset, cursor: cursors.current.get('collections:' + collectionOffset) })
        : await toolsApi.collections(connection, collectionOffset)
      if ('next_cursor' in value && typeof value.next_cursor === 'string' && 'next_start' in value) cursors.current.set('collections:' + value.next_start, value.next_cursor)
      if (alive.current) {
        const next = 'scanned_count' in value && typeof value.scanned_count === 'number' ? collectionOffset + value.scanned_count : collectionOffset + value.items.length
        setCollectionOffset(next)
        setCollections(current => [...new Map([...current, ...value.items].map(item => [item.key, item])).values()])
        setCollectionTotal('next_start' in value ? value.next_start == null ? next : Number(value.next_start) + 1
          : !value.items.length ? next : value.total_known === true ? value.total : Math.max(value.total, next + 1)); setCollectionError('')
      }
    } catch (e) { if (alive.current) setCollectionError(toolError(e)) }
    finally { collectionLock.current = false; if (alive.current) setCollectionsLoading(false) }
  }
  async function publish() {
    if (!pending || lock.current) return
    lock.current = true; setBusy(true); setError('')
    try {
      const signature = JSON.stringify([sourceId, baseId, pending.item.key, parser, pending.pins, privateLibrary])
      if (importRequest.current?.signature !== signature) importRequest.current = { signature, id: crypto.randomUUID() }
      const value = sourceId ? await connectorsApi.importPdf(sourceId, baseId, pending.item.key, parser, pending.pins, !privateLibrary,
        importRequest.current.id, operation => { if (alive.current) setImportOperation(operation) })
        : await toolsApi.importPdf(connection, baseId, pending.item.key, parser, pending.pins)
      importRequest.current = null
      if (alive.current) { onImported(value); setPending(null); setImportOperation(null) }
    } catch (e) { if (alive.current) { setError(toolError(e)); setPending(null) } }
    finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  const nextAttachment = attachments ? nextAttachmentStart(attachments, attachmentStart) : null
  const nextItem = page ? page.next_start !== undefined ? page.next_start : search.start + 25 < page.total ? search.start + 25 : null : null
  const options = parsers.length ? parsers.filter(x => x.available).map(x => ({ value: x.id, label: x.label })) : [{ value: 'pdfplumber', label: 'pdfplumber' }]
  return <div className="zotero-library" aria-busy={busy}>
    {canManage && <ZoteroSyncPanel onMetadataChanged={onMetadataChanged} connection={connection} baseId={baseId} onImported={onImported} />}
    {canManage && device && device.backend !== 'web' && <><Button size="small" onClick={() => setDiscovery(value => !value)}>{discovery ? '收起分类发现' : '查看分类新增附件'}</Button>
      {discovery && <fieldset className="library-picker" disabled={busy}><LibraryCollections connection={device} baseId={baseId} disabled={busy} onChoose={({ expected_version, expected_server_id }, _filename, item) => setPending({ item, pins: { expected_version, expected_server_id } })} /></fieldset>}</>}
    <form className="zotero-search" onSubmit={e => { e.preventDefault(); setPreviousItemPages([]); browse() }}>
      <Select aria-label="Zotero 分类" virtual={false} value={collection} disabled={busy} onChange={setCollection} options={[{ value: '', label: '连接范围内全部分类' }, ...collections.map(x => ({ value: x.key, label: (x.parent ? '↳ ' : '') + x.name }))]} />
      <Input aria-label="检索 Zotero" value={query} onChange={e => setQuery(e.target.value)} maxLength={300} placeholder="标题、作者、年份" disabled={busy} />
      <Input aria-label="Zotero 标签" value={tag} onChange={e => setTag(e.target.value)} maxLength={200} placeholder="标签" disabled={busy} />
      <Button htmlType="submit" disabled={busy}>搜索</Button>
    </form>
    {(collectionTotal > collectionOffset || collectionError) && <Button size="small" disabled={collectionsLoading} onClick={() => void moreCollections()}>{collectionError ? '重试分类' : '加载更多分类'}</Button>}
    {collectionError && <Alert type="warning" title={collectionError} />}
    {error && <Alert type="error" title={error} role="alert" />}
    {loading ? <Spin size="small" /> : page && <>
      {!page.items.length && <p>没有匹配的文献</p>}
      <div className="zotero-results">{page.items.map(item => <button key={item.key} type="button" className={'zotero-result' + (selected === item.key ? ' is-selected' : '')} disabled={busy} onClick={() => { setError(''); setAttachments(null); setAttachmentStart(0); setPreviousPages([]); setSelected(item.key); setAttachmentRevision(x => x + 1) }}>
        <strong>{item.title}</strong><span>{item.authors}{item.date && ' · ' + item.date}</span>
      </button>)}</div>
      <div className="zotero-actions"><Button size="small" disabled={busy || !previousItemPages.length} onClick={() => { browse(previousItemPages.at(-1) ?? 0); setPreviousItemPages(values => values.slice(0, -1)) }}>上一页</Button>
        <span>{page.total_known === false ? `已读取 ${page.start + page.items.length} 条` : `${page.total} 条`}</span><Button size="small" disabled={busy || nextItem === null} onClick={() => { setPreviousItemPages(values => [...values, search.start]); browse(nextItem!) }}>下一页</Button></div>
    </>}
    {selected && <section className="zotero-attachments"><h3>{attachments?.item.title ?? '正在读取附件…'}</h3>
      {attachments && <><p>{[attachments.item.authors, attachments.item.date, attachments.item.doi].filter(Boolean).join(' · ')}</p>
        {!attachments.items.some(x => x.is_pdf) && <p>当前页没有可导入的 PDF 附件</p>}
        <div className="zotero-actions"><Button size="small" onClick={() => setNoteTarget('')}>查看文献笔记</Button><Button size="small" href={toolsApi.exportUrl(connection, selected, 'bibtex')}>导出 BibTeX</Button><Button size="small" href={toolsApi.exportUrl(connection, selected, 'ris')}>导出 RIS</Button></div>
        {attachments.items.filter(x => x.is_pdf).map(item => <div key={item.key} className="zotero-attachment"><span>{item.filename || item.title}</span><Button size="small" onClick={() => setNoteTarget(item.key)}>查看批注</Button>{canManage && <Button size="small" aria-label={'导入并解析 ' + (item.filename || item.title)} disabled={busy} onClick={() => setPending({ item, pins: { expected_version: item.version, expected_server_id: attachments.server_id ?? page?.server_id } })}>导入并解析</Button>}</div>)}
        {(previousPages.length > 0 || nextAttachment !== null) && <div className="zotero-actions"><Button size="small" disabled={!attachmentStart || busy} onClick={() => { setAttachments(null); setAttachmentStart(previousPages.at(-1) ?? 0); setPreviousPages(last => last.slice(0,-1)) }}>上一页附件</Button><Button size="small" disabled={busy || nextAttachment === null} onClick={() => { setAttachments(null); setPreviousPages(last => [...last, attachmentStart]); setAttachmentStart(nextAttachment!) }}>下一页附件</Button></div>}
      </>}
    </section>}
    <Modal open={noteTarget !== null} title="Zotero 笔记与批注" footer={null} onCancel={() => setNoteTarget(null)}>{noteTarget !== null && selected && <ZoteroNotesPanel key={selected + ':' + noteTarget} connection={connection} item={selected} baseId={baseId} attachment={noteTarget} canManage={canManage} privateLibrary={privateLibrary} />}</Modal>
    <Modal open={!!pending} title="导入 Zotero 文献" okText="确认导入" cancelText="取消" confirmLoading={busy} closable={!busy} maskClosable={!busy} cancelButtonProps={{ disabled: busy }} okButtonProps={{ disabled: !options.some(x => x.value === parser) }} onCancel={() => { if (!busy) setPending(null) }} onOk={() => void publish()}>
      <p>{pending?.item.filename || pending?.item.title}</p><p>{privateLibrary ? '导入后仅自己可见，并保留独立文献副本。' : '导入后团队可见，并保留独立文献副本。'}相同文件会复用已有解析结果。</p>
      {busy && importOperation && <p role="status">{importOperation.state === 'materializing' ? '正在保存已校验的附件…' : '已提交，正在等待附件。关闭页面后任务仍会继续。'}<Button size="small" onClick={() => void connectorsApi.cancelImport(importOperation.operation_id).then(setImportOperation).catch(error => setError(toolError(error)))}>取消本次导入</Button></p>}
      <label>解析方式<Select aria-label="Zotero 导入解析方式" virtual={false} value={parser} options={options} onChange={setParser} disabled={busy} /></label>
    </Modal>
  </div>
}
