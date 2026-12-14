import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { knowledgeChatApi } from '../api/knowledgeChat'
import { publicRetrieval, retrievalLabel } from '../monitoring/knowledgeProgress'
import { ZoteroResearchResults } from '../components/ZoteroResearchResults'

afterEach(() => { cleanup(); vi.restoreAllMocks() })

const summary = {
  purpose: 'inventory' as const, scan_complete: false, exact_count: false,
  raw_records_seen: 25, unique_papers: 20, screened_papers: 12,
  direct_count: 3, related_count: 2, uncertain_count: 15, excluded_count: 0,
  unresolved_duplicate_groups: 1, can_resume: true, semantic: false, fulltext: false,
  scope_names: ['本机 Zotero'], warnings: ['尚未完成扫描'],
}

it('labels Zotero progress with actual scope and partial counts instead of the old knowledge base', () => {
  const result = publicRetrieval({ base_id: 'a', base_name: 'Tao旧知识库', scope_mode: 'selected',
    document_count: 0, mode: 'zotero_research', action: 'zotero_scan', zotero_research: { ...summary, private_abstract: 'secret' } }, 'a')!
  expect(result.zotero_research).toEqual(summary)
  const label = retrievalLabel(result)
  expect(label).toContain('本机 Zotero')
  expect(label).toContain('已确认 3')
  expect(label).toContain('部分结果')
  expect(label).not.toContain('Tao')
  expect(publicRetrieval({ ...result, available: false }, 'a')?.zotero_research).toBeUndefined()
  expect(publicRetrieval({ ...result, zotero_research: { ...summary, direct_count: -1 } }, 'a')?.zotero_research).toBeUndefined()
})

it('loads result pages on demand and renders evidence as text', async () => {
  vi.spyOn(knowledgeChatApi, 'zoteroResults').mockImplementation(async (_cid, _rid, offset) => ({
    run_id: 'run-a', offset: offset ?? 0, total: 21, summary,
    items: [{ id: `paper-${offset}`, title: offset ? '第二页论文' : 'Clock constraints', authors: 'Zhao', date: '2026', doi: '',
      relation: 'direct', reason: '摘要说明宽巷固定', subtype: 'WL', evidence_level: 'abstract',
      evidence: [{ field: 'abstract', quote: '<script>not executed</script>' }],
      source_item_keys: [{ connection_id: 'c', key: 'PAPER001', version: 1 }] }],
  }))
  render(<ZoteroResearchResults conversationId="chat-a" runId="run-a" />)
  expect(screen.queryByText('Clock constraints')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '查看完整检索结果' }))
  expect(await screen.findByText('Clock constraints')).toBeInTheDocument()
  expect(screen.getByText('<script>not executed</script>')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '下一页检索结果' }))
  await waitFor(() => expect(screen.getByText('第二页论文')).toBeInTheDocument())
  expect(screen.getByRole('button', { name: '下一页检索结果' })).toBeDisabled()
})
