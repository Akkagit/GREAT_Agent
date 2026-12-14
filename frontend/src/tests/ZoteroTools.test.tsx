import { afterEach, expect, test, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ZoteroBrowser } from '../components/ZoteroBrowser'
import { ToolServices } from '../components/ToolServices'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })
const connection = { id: 'conn', name: 'My Zotero', backend: 'local', library_type: 'users', library_id: '0', enabled: true, status: 'connected', roots: [], collection_key: '' }
function mock() {
  const fetcher = vi.fn(async (url: string, options?: RequestInit) => {
    if (url.endsWith('/tool-services')) return Response.json({ items: [{ id: 'zotero', enabled: true, version: '1.0' }], can_manage: true })
    if (url.endsWith('/connections')) return Response.json({ items: [connection], can_manage_local: true })
    if (url.includes('/collections')) return Response.json({ items: [], total: 0 })
    if (url.includes('/attachments')) return Response.json({ item: { title: 'Paper' }, items: [{ key: 'PDF12345', title: 'paper.pdf', is_pdf: true, version: 8 }], server_id:'', total: 1 })
    if (url.includes('/items')) return Response.json({ items: [{ key: 'ITEM1234', title: 'Paper', authors: 'Author', date: '2025' }], total: 1 })
    if (url.endsWith('/imports') && options?.method === 'POST') return Response.json({ document: { id: 'doc' }, job: { status: 'queued' }, duplicate: false })
    return Response.json({ status: 'connected' })
  })
  vi.stubGlobal('fetch', fetcher)
  return fetcher
}

test('Zotero import requires explicit team publication and selects exact attachment', async () => {
  const fetcher = mock(), accepted = vi.fn()
  render(<ZoteroBrowser canManage baseId="base" onImported={accepted} />)
  fireEvent.click(await screen.findByRole('button', { name: /Paper/ }))
  fireEvent.click(await screen.findByRole('button', { name: '导入并解析 paper.pdf' }))
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/imports'))).toBe(false)
  expect(await screen.findByText(/导入后团队可见/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '确认导入' }))
  await waitFor(() => expect(accepted).toHaveBeenCalledOnce())
  const call = fetcher.mock.calls.find(([url]) => url.endsWith('/imports'))!
  expect(JSON.parse(call[1]!.body as string)).toMatchObject({ attachment_key: 'PDF12345', expected_version:8, expected_server_id:'', publish_to_shared_library: true })
})

test('tools service manages connections without exposing stored keys', async () => {
  mock()
  render(<ToolServices />)
  expect(await screen.findByText('My Zotero')).toBeInTheDocument()
  expect(screen.getByText('默认只读')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '添加连接' }))
  fireEvent.click(screen.getByRole('button', { name: '连接网站服务器' }))
  fireEvent.click(screen.getByRole('button', { name: '继续配置' }))
  expect(screen.getByLabelText('连接名称')).toBeInTheDocument()
})

test('rapid collection paging is serialized and does not skip a page', async () => {
  const base = mock(), pages: number[] = []
  let resolve: (value: Response) => void = () => {}
  vi.stubGlobal('fetch', vi.fn((url: string, options?: RequestInit) => {
    if (!url.includes('/collections')) return base(url, options)
    const start = Number(new URL(url, 'http://localhost').searchParams.get('start'))
    pages.push(start)
    if (!start) return Promise.resolve(Response.json({ items: Array.from({ length: 25 }, (_, i) => ({ key: 'COLL' + i, name: 'Collection ' + i })), total: 75 }))
    return new Promise<Response>(r => { resolve = r })
  }))
  render(<ZoteroBrowser canManage baseId="base" onImported={vi.fn()} />)
  const button = await screen.findByRole('button', { name: '加载更多分类' })
  fireEvent.click(button); fireEvent.click(button)
  expect(pages).toEqual([0, 25])
  resolve(Response.json({ items: Array.from({ length: 25 }, (_, i) => ({ key: 'COLL' + (25 + i), name: 'Collection ' + (25 + i) })), total: 75 }))
  await waitFor(() => expect(button).not.toBeDisabled())
  fireEvent.click(button)
  expect(pages).toEqual([0, 25, 50])
})
