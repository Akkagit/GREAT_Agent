import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { Alert, Button, Input, Space } from 'antd'
import { toolsApi, toolError, type DiscoveryCursor, type SelectedAttachment, type ZoteroItem } from '../api/tools'

type Props = {
  connection: string
  collection: string
  childrenIncluded: boolean
  disabled: boolean
  onChoose: (value: SelectedAttachment, filename: string, row: ZoteroItem) => void
  scopeControls?: ReactNode
  renderAttachments: (row: ZoteroItem, server?: string) => ReactNode
}

const initialFilters = { journal: '', year: '', type: '' }
type Filters = typeof initialFilters
const resultLimit = 20
const journalName = (row: ZoteroItem) => (row.publication_title ?? '').trim().replace(/\s+/g, ' ')
const publicationYear = (row: ZoteroItem) => row.date?.match(/\b(?:18|19|20|21)\d{2}\b/)?.[0] ?? ''
const fileName = (row: ZoteroItem) => row.filename || row.title
const typeNames: Record<string, string> = {
  journalArticle: '期刊论文', conferencePaper: '会议论文', preprint: '预印本',
  thesis: '学位论文', book: '图书', attachment: 'PDF 附件',
}

function doiValue(value = '') {
  const doi = value.trim().toLowerCase().replace(/^(?:https?:\/\/(?:dx\.)?doi\.org\/|doi:\s*)/, '')
  return /^10\.\d+\/\S+$/.test(doi) ? doi : ''
}

function paperKey(row: ZoteroItem) {
  const doi = row.is_pdf ? '' : doiValue(row.doi)
  return doi ? 'doi:' + doi : 'item:' + row.key
}

function groupResults(rows: ZoteroItem[]) {
  const byKey = new Map(rows.map(row => [row.key, row]))
  const groups = new Map<string, { records: Map<string, ZoteroItem>; pdfs: ZoteroItem[] }>()
  for (const row of rows) {
    if (row.item_type === 'note' || row.item_type === 'annotation') continue
    if (row.item_type === 'attachment' && !row.is_pdf) continue
    // 已读到父条目时，将 PDF 放在对应论文下面；独立 PDF 也能选择。
    const record = row.is_pdf && row.parent_key ? byKey.get(row.parent_key) ?? row : row
    const key = paperKey(record)
    const group = groups.get(key) ?? { records: new Map<string, ZoteroItem>(), pdfs: [] }
    group.records.set(record.key, record)
    if (row.is_pdf) group.pdfs.push(row)
    groups.set(key, group)
  }
  return groups
}

async function readPage(props: Pick<Props, 'connection' | 'collection' | 'childrenIncluded'>, q: string,
  cursor: DiscoveryCursor | null, signal: AbortSignal) {
  const { connection, collection, childrenIncluded } = props
  if (collection) {
    return toolsApi.collectionItems(connection, collection, childrenIncluded, cursor, signal, undefined, q)
  }
  const start = cursor?.start ?? 0
  const page = await toolsApi.items(connection, { q, tag: '', collection: '', start }, signal)
  const offset = start + page.items.length
  const moreAvailable = page.items.length > 0 && (page.total_known === false || offset < page.total)
  const more = page.next_start === undefined ? (moreAvailable ? offset : null) : page.next_start
  return {
    ...page, coverage: undefined,
    next_cursor: more == null ? null : { collection_index: 0, start: more, expected_collection_key: '' },
  }
}

export function LibrarySearch(props: Props) {
  const [request, setRequest] = useState({ q: '', revision: 0 })
  const [filters, setFilters] = useState(initialFilters)
  return <div className="library-browse">
    <Input.Search aria-label="检索 Zotero" placeholder="标题、作者、期刊名或 DOI"
      allowClear maxLength={300} enterButton="搜索" disabled={props.disabled}
      onSearch={q => setRequest(old => ({ q: q.trim(), revision: old.revision + 1 }))} />
    {props.scopeControls && <Space wrap>{props.scopeControls}</Space>}
    <SearchResults key={JSON.stringify([props.connection, props.collection, props.childrenIncluded, request.revision])}
      {...props} q={request.q} filters={filters}
      onFilter={(field, value) => setFilters(old => ({ ...old, [field]: value }))} />
  </div>
}

function SearchResults({ connection, collection, childrenIncluded, disabled, onChoose, renderAttachments, q, filters, onFilter }: Props & {
  q: string; filters: Filters; onFilter: (field: keyof Filters, value: string) => void
}) {
  const [rows, setRows] = useState<ZoteroItem[]>([])
  const [loading, setLoading] = useState(true)
  const [warning, setWarning] = useState('')
  const [error, setError] = useState('')
  const [server, setServer] = useState<string>()
  const [onlyListedPdf, setOnlyListedPdf] = useState(false)
  const [limit, setLimit] = useState(resultLimit)
  const [open, setOpen] = useState('')
  const [selected, setSelected] = useState(new Map<string, ZoteroItem>())
  const doi = doiValue(q)
  const searchText = doi ? '' : q

  useEffect(() => {
    const controller = new AbortController()
    const byKey = new Map<string, ZoteroItem>()
    async function read() {
      let cursor: DiscoveryCursor | null = null
      let instance: string | undefined
      let version = ''
      do {
        const page = await readPage({ connection, collection, childrenIncluded }, searchText, cursor, controller.signal)
        if (controller.signal.aborted) return
        if ((instance !== undefined && page.server_id !== undefined && instance !== page.server_id)
          || (version && page.source_version && version !== page.source_version)) {
          throw new Error('读取期间 Zotero 文献库发生变化，请重新搜索。')
        }
        instance ??= page.server_id
        version ||= page.source_version ?? ''
        setServer(instance)
        for (const row of page.items) byKey.set(row.key, row)
        setRows([...byKey.values()])
        if (page.coverage?.hierarchy_truncated) setWarning('只读取了部分子分类，可直接选择具体分类。')
        const next = page.next_cursor
        if (next && (next.collection_index < (cursor?.collection_index ?? 0)
          || (next.collection_index === (cursor?.collection_index ?? 0) && next.start <= (cursor?.start ?? 0)))) {
          throw new Error('Zotero 返回的分页位置无效，请重新搜索。')
        }
        cursor = next
      } while (cursor)
    }
    void read().catch(e => {
      if (!controller.signal.aborted) setError(toolError(e))
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false)
    })
    return () => controller.abort()
  }, [connection, collection, childrenIncluded, searchText])

  const groups = useMemo(() => groupResults(rows), [rows])
  const journals = new Map<string, string>()
  if (filters.journal) journals.set(filters.journal.toLowerCase(), filters.journal)
  for (const row of rows) {
    const name = journalName(row)
    if (!name) continue
    const key = name.toLowerCase()
    const previous = journals.get(key)
    if (!previous || (previous === previous.toUpperCase() && name !== name.toUpperCase())) journals.set(key, name)
  }
  const journalOptions = [...journals].sort(([, a], [, b]) => a.localeCompare(b))
  const years = [...new Set([...rows.map(publicationYear), filters.year].filter(Boolean))].sort().reverse()
  const matches = [...groups].flatMap(([id, { records, pdfs }]) => {
    if (onlyListedPdf && !pdfs.length) return []
    const record = [...records.values()].find(row =>
      (!doi || doiValue(row.doi) === doi)
      && (!filters.journal || journalName(row).toLowerCase() === filters.journal.toLowerCase())
      && (!filters.year || publicationYear(row) === filters.year)
      && (!filters.type || row.item_type === filters.type))
    return record ? [{ id, record, records: [...records.values()], pdfs }] : []
  })
  const visible = matches.slice(0, limit)
  const singlePdfs = visible.flatMap(({ pdfs }) => pdfs.length === 1 ? pdfs : [])

  function filter(field: keyof typeof filters, value: string) {
    onFilter(field, value)
    setLimit(resultLimit)
    setOpen('')
  }

  function togglePdf(pdf: ZoteroItem, checked: boolean) {
    setSelected(old => {
      const next = new Map(old)
      if (checked) next.set(pdf.key, pdf)
      else next.delete(pdf.key)
      return next
    })
  }

  function addSelected() {
    // 与单个附件选择共用提交入口。此时只加入清单，建库时再接收文件。
    for (const row of selected.values()) {
      onChoose({ connection, attachment_key: row.key, expected_version: row.version, expected_server_id: server },
        fileName(row), row)
    }
    setSelected(new Map())
  }

  return <>
    <Space wrap>
      <label>期刊<select value={filters.journal.toLowerCase()}
        onChange={e => filter('journal', journals.get(e.target.value) ?? '')}>
        <option value="">全部期刊</option>
        {journalOptions.map(([key, name]) => <option key={key} value={key}>{name}</option>)}
      </select></label>
      <label>年份<select value={filters.year} onChange={e => filter('year', e.target.value)}>
        <option value="">全部年份</option>
        {years.map(year => <option key={year}>{year}</option>)}
      </select></label>
      <label>类型<select value={filters.type} onChange={e => filter('type', e.target.value)}>
        <option value="">全部类型</option>
        {Object.entries(typeNames).map(([value, name]) => <option key={value} value={value}>{name}</option>)}
      </select></label>
      <label><input type="checkbox" checked={onlyListedPdf} onChange={e => {
        setOnlyListedPdf(e.target.checked); setLimit(resultLimit); setOpen('')
      }} /> 仅显示已列出 PDF</label>
    </Space>
    {error && <Alert type="error" title={error + ' 下方仅显示已读取结果。'} />}
    {warning && <Alert type="warning" title={warning} />}
    {rows.some(row => row.item_type === 'journalArticle')
      && rows.every(row => row.publication_title === undefined)
      && <small>更新 Zotero 连接助手后可按期刊筛选。现在可以在搜索框输入期刊名。</small>}
    <strong role="status">{loading
      ? '正在读取 Zotero… 已匹配 ' + matches.length + ' 条'
      : (error || warning ? '已匹配 ' : '检索结果 · ') + matches.length + ' 条'}</strong>
    {!loading && !error && !warning && !matches.length && <p>没有符合条件的书目。</p>}
    <Space wrap>
      <Button size="small" disabled={disabled || !singlePdfs.length}
        onClick={() => setSelected(old => new Map([...old, ...singlePdfs.map(row => [row.key, row] as const)]))}>
        勾选当前书目中的单个 PDF
      </Button>
      <Button size="small" disabled={disabled || !selected.size} onClick={addSelected}>
        添加已勾选的 PDF（{selected.size}）
      </Button>
    </Space>
    {visible.map(({ id, record, records, pdfs }) => {
      const details = records.find(row => row.key === open)
      const journal = journals.get(journalName(record).toLowerCase())
      return <article className="library-search-result" key={id}>
        <strong>{record.title || record.filename}</strong>
        <small>{[record.authors, journal, publicationYear(record)].filter(Boolean).join(' · ')}</small>
        <div className="library-search-pdfs">{pdfs.map(pdf => <label key={pdf.key}>
          <input type="checkbox" checked={selected.has(pdf.key)} disabled={disabled}
            onChange={e => togglePdf(pdf, e.target.checked)} />
          <span>{fileName(pdf)}</span>
        </label>)}</div>
        <Space wrap>{records.filter(row => !row.is_pdf).map((row, index) =>
          <Button key={row.key} size="small" disabled={disabled} aria-expanded={open === row.key}
            onClick={() => setOpen(open === row.key ? '' : row.key)}>
            {open === row.key ? '收起附件' : '查看附件'}{records.length > 1 ? ' · 记录 ' + (index + 1) : ''}
          </Button>)}</Space>
        {details && renderAttachments(details, server)}
      </article>
    })}
    {visible.length < matches.length && <Button onClick={() => setLimit(n => n + resultLimit)}>显示更多结果</Button>}
  </>
}
