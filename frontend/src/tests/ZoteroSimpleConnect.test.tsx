import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ZoteroSimpleConnect } from '../components/ZoteroSimpleConnect'

beforeEach(() => {
  Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: vi.fn(() => 'blob:desktop-package') })
  Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: vi.fn() })
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
})
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

function fixture() {
  const state = { available: true, status: 'paired', downloads: 0, failedDownload: false }
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/windows/status')) return Response.json({ available: state.available, platform: 'windows' })
    if (url.endsWith('/pairings')) return Response.json({ pairing_id: 'attempt', code: 'one-use-secret', expires_in: 300, expires_at: Date.now() / 1000 + 300 })
    if (url.endsWith('/client/windows')) {
      state.downloads++
      return state.failedDownload ? Response.json({ detail: '下载暂时失败。' }, { status: 503 }) : new Response('zip-test', { headers: { 'Content-Type': 'application/zip' } })
    }
    if (url.endsWith('/pairings/attempt')) return Response.json({ status: state.status, connection_id: 'this-device', online: true, enabled: true, revoked: false })
    if (url.endsWith('/this-device/test')) return Response.json({ status: 'connected' })
    throw new Error('Unexpected API ' + url + ' ' + init?.method)
  })
  vi.stubGlobal('fetch', fetcher)
  return { state, fetcher }
}

test('simple connection downloads a scoped package and automatically verifies its exact pairing', async () => {
  const { fetcher } = fixture(), done = vi.fn()
  render(<ZoteroSimpleConnect onCancel={vi.fn()} onConnected={done} onManual={vi.fn()} />)
  expect(screen.queryByLabelText('本机附件文件夹')).not.toBeInTheDocument()
  expect(screen.queryByLabelText('配对命令')).not.toBeInTheDocument()
  const download = await screen.findByRole('button', { name: '下载连接包' })
  await waitFor(() => expect(download).toBeEnabled())
  fireEvent.click(download)
  expect(await screen.findByText('这台电脑已连接')).toBeInTheDocument()
  const create = fetcher.mock.calls.find(([url]) => url.endsWith('/pairings'))!
  expect(JSON.parse(create[1]!.body as string)).toEqual({ name: '我的电脑', library_type: 'users', library_id: '0', collection_key: '' })
  const packageCall = fetcher.mock.calls.find(([url]) => url.endsWith('/client/windows'))!
  expect(JSON.parse(packageCall[1]!.body as string)).toEqual({ pairing_id: 'attempt', code: 'one-use-secret' })
  expect(screen.queryByText('one-use-secret')).not.toBeInTheDocument()
  expect(HTMLAnchorElement.prototype.click).toHaveBeenCalledOnce()
  expect(fetcher.mock.calls.some(([url]) => url.includes('/this-device/test'))).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: '完成连接' }))
  expect(done).toHaveBeenCalledWith('this-device')
})

test('unavailable executable cannot be downloaded and retains a manual fallback', async () => {
  const { state, fetcher } = fixture(); state.available = false
  const manual = vi.fn()
  render(<ZoteroSimpleConnect onCancel={vi.fn()} onConnected={vi.fn()} onManual={manual} />)
  expect(await screen.findByText('Windows 连接助手暂未准备好，请稍后刷新。')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '下载连接包' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '手动连接（高级）' }))
  expect(manual).toHaveBeenCalledOnce()
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/pairings'))).toBe(false)
})

test('retry after a failed package response reuses the pending pairing', async () => {
  const { state, fetcher } = fixture(); state.failedDownload = true
  render(<ZoteroSimpleConnect onCancel={vi.fn()} onConnected={vi.fn()} onManual={vi.fn()} />)
  const download = await screen.findByRole('button', { name: '下载连接包' })
  await waitFor(() => expect(download).toBeEnabled()); fireEvent.click(download)
  expect(await screen.findByText('下载暂时失败。')).toBeInTheDocument()
  state.failedDownload = false
  fireEvent.click(screen.getByRole('button', { name: '重新下载连接包' }))
  expect(await screen.findByText('这台电脑已连接')).toBeInTheDocument()
  expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/pairings'))).toHaveLength(1)
})

test('cancel fences a delayed package response and never launches a download', async () => {
  const { fetcher } = fixture(), cancelled = vi.fn()
  const original = fetcher.getMockImplementation()!
  let resolve!: (value: Response) => void
  fetcher.mockImplementation(async (url: string, init?: RequestInit) => url.endsWith('/client/windows') ? new Promise<Response>(r => { resolve = r }) : original(url, init))
  render(<ZoteroSimpleConnect onCancel={cancelled} onConnected={vi.fn()} onManual={vi.fn()} />)
  const download = await screen.findByRole('button', { name: '下载连接包' })
  await waitFor(() => expect(download).toBeEnabled()); fireEvent.click(download)
  await waitFor(() => expect(resolve).toBeTypeOf('function'))
  fireEvent.click(screen.getByRole('button', { name: '取消连接' }))
  resolve(new Response(new Blob(['late'])))
  await waitFor(() => expect(cancelled).toHaveBeenCalledOnce())
  expect(HTMLAnchorElement.prototype.click).not.toHaveBeenCalled()
})
test('server-expired attempts are replaced rather than retrying an unusable package', async () => {
  const { state, fetcher } = fixture(); state.status = 'expired'
  render(<ZoteroSimpleConnect onCancel={vi.fn()} onConnected={vi.fn()} onManual={vi.fn()} />)
  const download = await screen.findByRole('button', { name: '下载连接包' })
  await waitFor(() => expect(download).toBeEnabled()); fireEvent.click(download)
  expect(await screen.findByText('连接包已过期，请重新下载后打开。')).toBeInTheDocument()
  state.status = 'paired'; fireEvent.click(screen.getByRole('button', { name: '重新下载连接包' }))
  expect(await screen.findByText('这台电脑已连接')).toBeInTheDocument()
  expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/pairings'))).toHaveLength(2)
})
