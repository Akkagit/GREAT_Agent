import { afterEach, expect, test, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ZoteroBrowser } from '../components/ZoteroBrowser'
import { LibrarySourcePicker } from '../components/LibrarySourcePicker'
import { connectorsApi } from '../api/connectors'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })
function fixture(paginated = false) {
  const jobs = new Map<string, unknown>()
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/connections')) return Response.json({ items: [
      { id: 'other', name: '另一台电脑', backend: 'bridge', enabled: true, library_type: 'users', library_id: '0' },
      { id: 'selected', name: '当前选择的来源', backend: 'connector', enabled: true, library_type: 'users', library_id: '0' },
    ] })
    if (url.includes('/tool-jobs/')) return Response.json({ state: 'succeeded', result: jobs.get(url.split('/tool-jobs/')[1]) })
    if (url.includes('/sources/source-a/') && !url.endsWith('/imports')) {
      const result = url.includes('/collections') ? { items: [], total: 0 }
        : url.includes('/attachments') ? { item: { title: 'Selected paper' }, items: [{ key: 'PDF12345', title: 'paper.pdf', is_pdf: true, version: 7 }], total: 1, server_id: 'library-identity' }
          : { items: [{ key: 'ITEM1234', title: 'Selected paper', authors: 'Researcher' }], total: 1 }
      const jobId = String(jobs.size + 1)
      if (paginated && url.includes('/items?')) {
        const start = Number(new URL(url, 'https://example.test').searchParams.get('start'))
        jobs.set(jobId, { ...result, items: [{ key: 'ITEM1234', title: start ? 'Second page' : 'Selected paper', authors: 'Researcher' }], start, total: null, total_known: false, scanned_count: 40,
          next_start: start ? null : 40, next_cursor: start ? null : 'version-bound-cursor' })
      } else jobs.set(jobId, { ...result, start: 0, total_known: true, scanned_count: result.items.length, next_start: null })
      return Response.json({ job_id: jobId, state: 'queued' }, { status: 202 })
    }
    if (url.includes('/collections')) return Response.json({ items: [], total: 0 })
    if (url.includes('/attachments')) return Response.json({ item: { title: 'Selected paper' }, items: [{ key: 'PDF12345', title: 'paper.pdf', is_pdf: true, version: 7 }], total: 1, server_id: 'library-identity' })
    if (url.includes('/notes')) return Response.json({ item: { title: 'Selected paper' }, items: [], total: 0, notice: '' })
    if (url.includes('/items')) return Response.json({ items: [{ key: 'ITEM1234', title: 'Selected paper', authors: 'Researcher' }], total: 1 })
    if (url.endsWith('/sources/source-a/imports') && init?.method === 'POST') return Response.json({ operation_id: 'import-a', state: 'waiting_file', result: null }, { status: 202 })
    if (url.endsWith('/source-imports/import-a')) return Response.json({ operation_id: 'import-a', state: 'succeeded', result: { document: { id: 'doc' }, job: { status: 'queued' } } })
    throw new Error('Unexpected API ' + url)
  })
  vi.stubGlobal('fetch', fetcher)
  return fetcher
}
test.each([true, false])('new source import preserves target visibility (private: %s) after confirmation', async privateLibrary => {
  const fetcher = fixture(), accepted = vi.fn()
  render(<ZoteroBrowser initialConnectionId="selected" sourceId="source-a" baseId="target-library" canManage privateLibrary={privateLibrary} onImported={accepted} />)
  fireEvent.click(await screen.findByRole('button', { name: /Selected paper/ }))
  fireEvent.click(await screen.findByRole('button', { name: '导入并解析 paper.pdf' }))
  expect(screen.getByText(privateLibrary ? /导入后仅自己可见/ : /导入后团队可见/)).toBeInTheDocument()
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/imports'))).toBe(false)
  fireEvent.click(screen.getByRole('button', { name: '确认导入' }))
  await waitFor(() => expect(accepted).toHaveBeenCalledOnce())
  const post = fetcher.mock.calls.find(([url]) => url.endsWith('/imports'))!
  expect(post[0]).toContain('/sources/source-a/imports')
  expect(JSON.parse(post[1]!.body as string)).toMatchObject({ base_id: 'target-library', publish_to_shared_library: !privateLibrary, expected_version: 7, expected_server_id: 'library-identity' })
  expect(fetcher.mock.calls.some(([url]) => url.includes('/connections/other/'))).toBe(false)
  expect(fetcher.mock.calls.some(([url]) => url.includes('/connections/selected/items'))).toBe(false)
  expect(fetcher.mock.calls.some(([url]) => url.includes('/sources/source-a/items?') && url.includes('request_id='))).toBe(true)
})

test('browsing without a library reads notes without requesting an empty library or importing', async () => {
  const fetcher = fixture()
  render(<ZoteroBrowser initialConnectionId="selected" sourceId="source-a" baseId="" onImported={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: /Selected paper/ }))
  fireEvent.click(await screen.findByRole('button', { name: '查看文献笔记' }))
  expect(await screen.findByText('本页没有笔记或批注')).toBeInTheDocument()
  expect(fetcher.mock.calls.some(([url]) => url.includes('/bases/'))).toBe(false)
  expect(screen.queryByRole('button', { name: '导入并解析 paper.pdf' })).not.toBeInTheDocument()
})

test('a connector source remains selectable when creating a literature library', async () => {
  const fetcher = fixture()
  render(<LibrarySourcePicker disabled={false} onChoose={vi.fn()} />)
  expect(await screen.findByRole('option', { name: /当前选择的来源/ })).toBeInTheDocument()
  fireEvent.change(screen.getByRole('combobox', { name: '设备连接' }), { target: { value: 'selected' } })
  await waitFor(() => expect(fetcher.mock.calls.some(([url]) => url.includes('/selected/collections'))).toBe(true))
})

test('source pagination follows server offsets and version cursors in both directions', async () => {
  const fetcher = fixture(true)
  render(<ZoteroBrowser initialConnectionId="selected" sourceId="source-a" baseId="" onImported={vi.fn()} />)
  await screen.findByRole('button', { name: /Selected paper/ })
  fireEvent.click(screen.getByRole('button', { name: '下一页' }))
  await screen.findByRole('button', { name: /Second page/ })
  fireEvent.click(screen.getByRole('button', { name: '上一页' }))
  await screen.findByRole('button', { name: /Selected paper/ })
  const pages = fetcher.mock.calls.filter(([url]) => url.includes('/sources/source-a/items?')).map(([url]) => new URL(url, 'https://example.test').searchParams)
  expect(pages.map(value => value.get('start'))).toEqual(['0', '40', '0'])
  expect(pages[1].get('cursor')).toBe('version-bound-cursor')
})

test('lost browse submission retries the same operation ID', async () => {
  const paths: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    paths.push(url)
    if (paths.length === 1) throw new TypeError('connection lost')
    return Response.json({ job_id: 'job', state: 'succeeded', result: { items: [], total: null, start: 0, scanned_count: 0, total_known: false } })
  }))
  await connectorsApi.browse('source-a', 'items', { start: 0 })
  expect(paths).toHaveLength(2)
  expect(paths[0]).toBe(paths[1])
})
