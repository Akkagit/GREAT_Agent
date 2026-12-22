import { useEffect, useState } from 'react'
import { Alert, Button } from 'antd'
import { LibrarySearch } from './LibrarySearch'
import { toolsApi, toolError, nextAttachmentStart, type DiscoveryCursor, type SelectedAttachment, type ToolConnection, type ZoteroCollection, type ZoteroItem } from '../api/tools'

const connectionStatus: Record<string, string> = { connected: '连接正常', unchecked: '未测试', unavailable: '连接不可用', disconnected: '已断开' }

interface Props { baseId?: string; disabled: boolean; onChoose: (value: SelectedAttachment, filename: string, row: ZoteroItem) => void }
export function LibrarySourcePicker(props: Props) {
  const [connections, setConnections] = useState<ToolConnection[]>([])
  const [id, setId] = useState('')
  const [revision, setRevision] = useState(0)
  const [error, setError] = useState('')
  useEffect(() => {
    const c = new AbortController()
    toolsApi.connections(c.signal).then(result => {
      if (c.signal.aborted) return
      const options = result.items.filter(row => row.enabled && (row.backend === 'bridge' || row.backend === 'connector' || (row.backend === 'local' && result.can_manage_local)))
      setConnections(options); setId(options[0]?.id ?? '')
      setError(options.length ? '' : '暂无本地 Zotero 连接，请在“技能管理 → 连接中心”绑定电脑并添加 Zotero。')
    }).catch(e => { if (!c.signal.aborted) setError(toolError(e)) })
    return () => c.abort()
  }, [revision])
  const connection = connections.find(row => row.id === id)
  return <fieldset className="library-picker" disabled={props.disabled}><label>设备连接<select value={id} onChange={e => setId(e.target.value)}>{connections.map(row => <option key={row.id} value={row.id}>{row.name} · {connectionStatus[row.status] ?? '状态未知'}</option>)}</select></label>
    <Button size="small" onClick={() => setRevision(r => r + 1)}>刷新连接</Button>
    {error && <Alert title={error} role="status" />}
    {connection && <LibraryCollections key={id + revision} connection={connection} {...props} />}
  </fieldset>
}
export function LibraryCollections({ connection, ...props }: Props & { connection: ToolConnection }) {
  const [rows, setRows] = useState<ZoteroCollection[]>([])
  const [start, setStart] = useState(0)
  const [loaded, setLoaded] = useState(false)
  const [next, setNext] = useState<number | null>(null)
  const [selected, setSelected] = useState(connection.collection_key || '')
  const [children, setChildren] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    const c = new AbortController()
    toolsApi.collections(connection.id, start, c.signal).then(page => {
      if (c.signal.aborted) return
      setLoaded(true)
      setRows(old => [...old, ...page.items.filter(row => !old.some(previous => previous.key === row.key))])
      const offset = start + page.items.length
      setNext(page.items.length && (page.total_known !== true || offset < page.total) ? offset : null)
      if (!start && props.baseId) setSelected(current => current || page.items[0]?.key || '')
    }).catch(e => { if (!c.signal.aborted) setError(toolError(e)) })
    return () => c.abort()
  }, [connection.id, start, props.baseId])
  const scopeControls = <><label>分类<select value={selected} onChange={e => setSelected(e.target.value)}>{!connection.collection_key && <option value="">全部书目</option>}{rows.map(row => <option key={row.key} value={row.key}>{rows.find(parent => parent.key === row.parent)?.name && rows.find(parent => parent.key === row.parent)?.name + ' / '}{row.name}</option>)}</select></label>
    {loaded && !rows.length && <p>此连接没有分类。</p>}
    {next !== null && <Button size="small" onClick={() => setStart(next)}>更多分类</Button>}
    <label><input type="checkbox" disabled={!selected || Boolean(connection.collection_key)} checked={children} onChange={e => setChildren(e.target.checked)} /> 包含子分类</label>
    {error && <Alert title={error} role="alert" />}
    {!loaded && !error && <span role="status">正在读取 Zotero 分类…</span>}
  </>
  if (props.baseId) return <>{scopeControls}
    {(selected || loaded) && <ItemPage key={selected + String(children)} connection={connection.id}
      collection={selected} childrenIncluded={children} {...props} />}
  </>
  return <LibrarySearch connection={connection.id} collection={selected} childrenIncluded={children}
    disabled={props.disabled} onChoose={props.onChoose} scopeControls={scopeControls}
    renderAttachments={(row, server) => <Attachments key={row.key} connection={connection.id}
      parent={row} server={server} {...props} />} />
}
function ItemPage({ connection, collection, childrenIncluded, baseId, ...props }: Props & { connection: string; collection: string; childrenIncluded: boolean }) {
  const [cursor, setCursor] = useState<DiscoveryCursor | null>(null)
  const [page, setPage] = useState<Awaited<ReturnType<typeof toolsApi.collectionItems>> | null>(null)
  const [parent, setParent] = useState<ZoteroItem | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    const c = new AbortController()
    const start = cursor?.start ?? 0
    const request = collection ? toolsApi.collectionItems(connection, collection, childrenIncluded, cursor, c.signal, baseId)
      : toolsApi.items(connection, { q: '', tag: '', collection: '', start }, c.signal).then(result => {
        const offset = start + result.items.length
        const more = result.next_start === undefined ? (result.items.length && (!result.total_known || offset < result.total) ? offset : null) : result.next_start
        return { ...result, next_cursor: more === null ? null : { start: more, collection_index: 0, expected_collection_key: '' } }
      })
    request.then(result => {
      if (!c.signal.aborted) setPage(result)
    }).catch(e => { if (!c.signal.aborted) setError(toolError(e)) })
    return () => c.abort()
  }, [connection, collection, childrenIncluded, cursor, baseId])
  return <div className="library-browse">{error && <Alert title={error} role="alert" />}
    {page && <><strong>{page.total_known === false ? '本页书目' : '分类书目'} · {page.total_known === false ? page.items.length : (page.total ?? page.items.length)}</strong>{!page.items.length && <p>此页暂无书目。</p>}{page.coverage?.hierarchy_truncated && <p>仅显示部分分类，请缩小分类范围。</p>}
      {page.items.map(row => <button type="button" key={row.key} aria-pressed={parent?.key === row.key} onClick={() => setParent(row)}>{row.title || row.filename}</button>)}
      {page.next_cursor && <Button onClick={() => { setCursor(page.next_cursor); setPage(null); setParent(null) }}>下一页书目</Button>}
      {parent && <Attachments key={parent.key} connection={connection} parent={parent} server={page.server_id} {...props} />}</>}
    </div>
}
function Attachments({ connection, parent, server, disabled, onChoose }: Props & { connection: string; parent: ZoteroItem; server?: string }) {
  const [start, setStart] = useState(0)
  const [page, setPage] = useState<Awaited<ReturnType<typeof toolsApi.attachments>> | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    if (parent.is_pdf) return
    const c = new AbortController()
    toolsApi.attachments(connection, parent.key, start, c.signal).then(result => {
      if (c.signal.aborted) return
      if (server !== undefined && result.server_id !== undefined && server !== result.server_id) throw new Error('设备实例已变更，请刷新连接。')
      setPage(result)
    }).catch(e => { if (!c.signal.aborted) setError(toolError(e)) })
    return () => c.abort()
  }, [connection, parent, start, server])
  const pdfs = parent.is_pdf ? [parent] : page?.items.filter(row => row.is_pdf) ?? []
  const next = page ? nextAttachmentStart(page, start) : null
  return <div className="library-attachments">{error && <Alert title={error} role="alert" />}
    {!page && !parent.is_pdf && !error && <span role="status">正在读取 PDF 附件…</span>}
    {(page || parent.is_pdf) && <strong>本页 PDF · {pdfs.length}</strong>}{pdfs.map(row => <Button disabled={disabled || parent.imported_attachment_keys?.includes(row.key)} key={row.key} onClick={() => onChoose({
      connection, attachment_key: row.key, expected_version: row.version, expected_server_id: page?.server_id ?? server,
    }, row.filename || row.title, row)}>{parent.imported_attachment_keys?.includes(row.key) ? '已导入 ' : '选择 '}{row.filename || row.title}</Button>)}
    {next !== null && <Button onClick={() => { setPage(null); setStart(next) }}>下一页附件</Button>}</div>
}
