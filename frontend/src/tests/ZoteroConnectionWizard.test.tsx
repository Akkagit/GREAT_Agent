import { afterEach, expect, test, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ToolServices } from '../components/ToolServices'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })
function setup(admin = true, failTest = false) {
  let failing = failTest
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/tool-services')) return Response.json({ items: [{ id: 'zotero', enabled: true }], can_manage: admin })
    if (url.endsWith('/connections') && init?.method === 'POST') return Response.json({ id: 'new', name: '云端阅读', backend: 'web', status: 'unchecked' }, { status: 201 })
    if (url.endsWith('/connections')) return Response.json({ items: [], can_manage_local: admin })
    if (url.endsWith('/new/test')) {
      if (failing) return Response.json({ detail: '密钥无法读取该文献库' }, { status: 403 })
      return Response.json({ status: 'connected' })
    }
    return Response.json({ items: [] })
  })
  vi.stubGlobal('fetch', fetcher)
  render(<ToolServices />)
  return { fetcher, recover: () => { failing = false } }
}
async function openCloud() {
  fireEvent.click(await screen.findByRole('button', { name: '添加连接' }))
  fireEvent.click(screen.getByRole('button', { name: '连接 Zotero 云端' }))
  expect(screen.getByText(/只读取已同步到 Zotero 云端/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '继续配置' }))
  fireEvent.change(screen.getByLabelText('连接名称'), { target: { value: '云端阅读' } })
  fireEvent.change(screen.getByLabelText('文献库 ID'), { target: { value: '12345' } })
  fireEvent.change(screen.getByLabelText('Zotero API 密钥'), { target: { value: 'private-key' } })
}
test('source choice explains computer locations and hides server configuration from members', async () => {
  setup(false)
  fireEvent.click(await screen.findByRole('button', { name: '添加连接' }))
  expect(screen.getByRole('button', { name: '连接我的电脑' })).toBeInTheDocument()
  expect(screen.getByText(/正在使用的电脑或另一台个人电脑/)).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '连接网站服务器' })).not.toBeInTheDocument()
})
test('cloud save and test are distinct, retry never creates duplicate connections', async () => {
  const { fetcher, recover } = setup(true, true)
  await openCloud()
  fireEvent.click(screen.getByRole('button', { name: '保存并检测' }))
  expect(await screen.findByText('密钥无法读取该文献库')).toBeInTheDocument()
  expect(screen.queryByText('连接已就绪')).not.toBeInTheDocument()
  expect(screen.queryByLabelText('Zotero API 密钥')).not.toBeInTheDocument()
  recover()
  fireEvent.click(screen.getByRole('button', { name: '重新检测' }))
  expect(await screen.findByText('连接已就绪')).toBeInTheDocument()
  expect(fetcher.mock.calls.filter(([url, init]) => url.endsWith('/connections') && init?.method === 'POST')).toHaveLength(1)
  expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/new/test'))).toHaveLength(2)
})
test('server setup explicitly refers to website host and defaults personal library to zero', async () => {
  const { fetcher } = setup()
  fireEvent.click(await screen.findByRole('button', { name: '添加连接' }))
  fireEvent.click(screen.getByRole('button', { name: '连接网站服务器' }))
  expect(screen.getByText(/运行 GREAT 网站后台的电脑/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '继续配置' }))
  expect(screen.getByLabelText('文献库 ID')).toHaveValue('0')
  expect(screen.getByLabelText('服务器附件目录')).toBeInTheDocument()
  expect(fetcher.mock.calls.some(([url, init]) => url.endsWith('/connections') && init?.method === 'POST')).toBe(false)
})
test('an unsuccessful status in a 200 response does not mark the connection ready', async () => {
  const { fetcher } = setup()
  const original = fetcher.getMockImplementation()!
  fetcher.mockImplementation(async (url: string, init?: RequestInit) => url.endsWith('/new/test') ? Response.json({ status: 'unavailable' }) : original(url, init))
  await openCloud()
  fireEvent.click(screen.getByRole('button', { name: '保存并检测' }))
  expect(await screen.findByText('Zotero 尚未通过连接检测，请检查配置后重试。')).toBeInTheDocument()
  expect(screen.queryByText('连接已就绪')).not.toBeInTheDocument()
})
test('lost save response requires checking the list before creating again', async () => {
  const { fetcher } = setup()
  const original = fetcher.getMockImplementation()!
  fetcher.mockImplementation(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/connections') && init?.method === 'POST') throw new TypeError('Failed to fetch')
    return original(url, init)
  })
  await openCloud()
  fireEvent.click(screen.getByRole('button', { name: '保存并检测' }))
  expect(await screen.findByText('保存结果尚未确认')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '重新检测' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '保存并检测' })).not.toBeInTheDocument()
  expect(fetcher.mock.calls.filter(([url, init]) => url.endsWith('/connections') && init?.method === 'POST')).toHaveLength(1)
})
test('cancel during a delayed save cannot replace a newly selected flow', async () => {
  const { fetcher } = setup()
  let resolve!: (value: Response) => void
  fetcher.mockImplementation(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/connections') && init?.method === 'POST') return new Promise<Response>(r => { resolve = r })
    if (url.endsWith('/tool-services')) return Response.json({ items: [{ id: 'zotero', enabled: true }], can_manage: true })
    return Response.json({ items: [], can_manage_local: true })
  })
  await openCloud()
  fireEvent.click(screen.getByRole('button', { name: '保存并检测' }))
  fireEvent.click(screen.getByRole('button', { name: '取消向导' }))
  fireEvent.click(await screen.findByRole('button', { name: '添加连接' }))
  fireEvent.click(screen.getByRole('button', { name: '连接网站服务器' }))
  resolve(Response.json({ id: 'old-save', name: 'late', backend: 'web' }))
  await waitFor(() => expect(screen.getByText(/运行 GREAT 网站后台的电脑/)).toBeInTheDocument())
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/old-save/test'))).toBe(false)
})
