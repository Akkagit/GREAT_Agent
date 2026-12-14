import { useEffect, useState } from 'react'
import { Alert, Button, Tag } from 'antd'
import { knowledgeChatApi } from '../api/knowledgeChat'
import type { ZoteroResearchPage } from '../api/knowledgeChat'

const labels = { direct: '直接相关', related: '相关方法', uncertain: '待核实', excluded: '未纳入' }

export function ZoteroResearchResults({ conversationId, runId }: { conversationId: string; runId: string }) {
  const [open, setOpen] = useState(false)
  const [offset, setOffset] = useState(0)
  const [page, setPage] = useState<ZoteroResearchPage>()
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    setLoading(true); setError(''); setPage(undefined)
    void knowledgeChatApi.zoteroResults(conversationId, runId, offset, controller.signal).then(value => {
      if (!controller.signal.aborted) setPage(value)
    }).catch(reason => {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : '检索结果暂不可用。')
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [conversationId, runId, offset, open])
  return <section aria-label="Zotero 检索结果" className="kw-zotero-results">
    <Button size="small" onClick={() => setOpen(value => !value)}>{open ? '收起检索结果' : '查看完整检索结果'}</Button>
    {open && <>
      {loading && <p role="status">正在读取检索结果…</p>}
      {error && <Alert type="warning" title={error} />}
      {page && <>
        <p className="kw-hint">书目记录 {page.total} 条 · {page.summary.exact_count ? '已完成盘点' : '包含待核实或尚未完成的结果'}</p>
        <ol start={offset + 1}>{page.items.map(item => <li key={item.id}>
          <p><strong>{item.title}</strong> <Tag>{labels[item.relation]}</Tag></p>
          <p>{item.authors} · {item.date}{item.subtype ? ` · ${item.subtype}` : ''}</p>
          <p>{item.reason}</p>
          {item.evidence.map((evidence, index) => <blockquote key={index}>{evidence.quote}</blockquote>)}
          <p className="kw-hint">{item.evidence_level === 'abstract' ? '摘要依据' : '标题线索'} · Zotero：{item.source_item_keys.map(source => source.key).join('、')}</p>
        </li>)}</ol>
        <Button size="small" aria-label="上一页检索结果" disabled={loading || offset === 0} onClick={() => setOffset(value => Math.max(0, value - 20))}>上一页</Button>{' '}
        <Button size="small" aria-label="下一页检索结果" disabled={loading || offset + 20 >= page.total} onClick={() => setOffset(value => value + 20)}>下一页</Button>
      </>}
    </>}
  </section>
}
