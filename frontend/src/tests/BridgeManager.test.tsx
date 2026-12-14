import { afterEach, expect, test, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { BridgeManager } from '../components/BridgeManager'

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

function renderManual(props: { onConnected?: (id: string) => void; onCancel?: () => void } = {}) {
  render(<BridgeManager setup {...props} />)
  fireEvent.click(screen.getByRole('button', { name: '手动连接（高级）' }))
}

function fixture() {
  const state = { status: 'pending', connection: 'new-device', online: false, expires: 300, generation: 0, testFails: false }
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/pairings') && init?.method === 'POST') return Response.json({ pairing_id: 'pair-' + ++state.generation, code: 'one-use-pair-code', expires_in: state.expires })
    if (url.includes('/pairings/pair-')) return Response.json({ status: state.status, ...(state.status === 'paired' ? { connection_id: state.connection } : {}) })
    if (url.endsWith('/devices')) return Response.json({ items: [
      { connection_id: 'old-device', name: 'Old Laptop', revoked: 0, online: true },
      ...(state.status === 'paired' ? [{ connection_id: state.connection, name: '我的电脑', revoked: 0, online: state.online }] : []),
    ] })
    if (url.endsWith('/new-device/test')) return state.testFails ? Response.json({ detail: 'Zotero 本地通信尚未开启。' }, { status: 502 }) : Response.json({ status: 'connected' })
    return Response.json({})
  })
  vi.stubGlobal('fetch', fetcher)
  return { state, fetcher }
}

async function prepare() {
  fireEvent.change(screen.getByLabelText('本机附件文件夹'), { target: { value: "C:\\Users\\研究者' $(unsafe)\\Zotero\\storage" } })
  fireEvent.click(screen.getByLabelText('已打开 Zotero 并开启本地通信'))
  fireEvent.click(screen.getByLabelText('已解压客户端并准备好 Python 3.11 或更高版本'))
  fireEvent.click(screen.getByRole('button', { name: '下一步：配对电脑' }))
}

test('device wizard clearly prepares the current computer before generating a code', async () => {
  const { fetcher } = fixture()
  renderManual()
  expect(screen.getByText(/读取你正在操作的这台电脑/)).toBeInTheDocument()
  expect(screen.getByText(/首次需要配对/)).toBeInTheDocument()
  expect(screen.getByRole('link', { name: '下载电脑连接程序 ZIP' })).toHaveAttribute('href', '/api/v1/tool-bridge/client')
  expect(screen.getByRole('button', { name: '下一步：配对电脑' })).toBeDisabled()
  expect(screen.getByLabelText('设备文献库 ID')).not.toBeVisible()
  await prepare()
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/pairings'))).toBe(false)
  fireEvent.click(screen.getByRole('button', { name: '生成配对码' }))
  expect(await screen.findByText('one-use-pair-code')).toBeInTheDocument()
  const pairCall = fetcher.mock.calls.find(([url]) => url.endsWith('/pairings'))!
  expect(JSON.parse(pairCall[1]!.body as string)).toMatchObject({ name: '我的电脑', library_type: 'users', library_id: '0', collection_key: '' })
  expect(screen.getByLabelText('配对命令')).toHaveTextContent('"C:\\Users\\研究者\' $(unsafe)\\Zotero\\storage"')
  expect(screen.getByLabelText('配对命令')).not.toHaveTextContent('one-use-pair-code')
  expect(screen.getByLabelText('配对命令')).toHaveTextContent('--allow-loopback-http')
})

test('connection verification ignores other online devices and requires this exact pairing plus test', async () => {
  const { state, fetcher } = fixture(), done = vi.fn()
  renderManual({ onConnected: done })
  await prepare()
  fireEvent.click(screen.getByRole('button', { name: '生成配对码' }))
  await screen.findByText('one-use-pair-code')
  fireEvent.click(screen.getByRole('button', { name: '下一步：检测连接' }))
  fireEvent.click(screen.getByRole('button', { name: '检测本机连接' }))
  expect(await screen.findByText(/尚未完成配对/)).toBeInTheDocument()
  expect(done).not.toHaveBeenCalled()
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/test'))).toBe(false)
  state.status = 'paired'
  fireEvent.click(screen.getByRole('button', { name: '检测本机连接' }))
  expect(await screen.findByText(/已配对，连接程序尚未在线/)).toBeInTheDocument()
  expect(done).not.toHaveBeenCalled()
  state.online = true
  fireEvent.click(screen.getByRole('button', { name: '检测本机连接' }))
  expect(await screen.findByText('这台电脑已连接')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '完成连接' }))
  expect(done).toHaveBeenCalledWith('new-device')
  expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/new-device/test'))).toHaveLength(1)
})

test('expired codes must be regenerated and a pending verification cannot complete after cancellation', async () => {
  const { state, fetcher } = fixture(), done = vi.fn(), cancel = vi.fn()
  renderManual({ onConnected: done, onCancel: cancel })
  await prepare()
  fireEvent.click(screen.getByRole('button', { name: '生成配对码' }))
  await screen.findByText('one-use-pair-code')
  fireEvent.click(screen.getByRole('button', { name: '下一步：检测连接' }))
  state.status = 'expired'
  fireEvent.click(screen.getByRole('button', { name: '检测本机连接' }))
  expect(await screen.findByText(/配对码已过期/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '返回配对步骤' }))
  fireEvent.click(screen.getByRole('button', { name: '重新生成配对码' }))
  await waitFor(() => expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/pairings'))).toHaveLength(2))
  fireEvent.click(screen.getByRole('button', { name: '下一步：检测连接' }))
  let resolve: (response: Response) => void = () => {}
  fetcher.mockImplementationOnce(() => new Promise<Response>(r => { resolve = r }))
  fireEvent.click(screen.getByRole('button', { name: '检测本机连接' }))
  fireEvent.click(screen.getByRole('button', { name: '取消连接' }))
  resolve(Response.json({ status: 'paired', connection_id: 'new-device' }))
  await waitFor(() => expect(cancel).toHaveBeenCalledOnce())
  expect(done).not.toHaveBeenCalled()
})

test('existing device management remains available and can open a new wizard', async () => {
  fixture()
  render(<BridgeManager />)
  expect(await screen.findByText('Old Laptop')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '连接另一台电脑' }))
  expect(screen.getByRole('heading', { name: '连接这台电脑的 Zotero' })).toBeInTheDocument()
})
test('default copy command works in CMD and the wizard explains the extraction directory', async () => {
  fixture()
  renderManual()
  await prepare()
  expect(screen.getByLabelText('命令行窗口')).toHaveValue('cmd')
  expect(screen.getByText(/双击 open-client.cmd/)).toBeInTheDocument()
  expect(screen.getByLabelText('检查客户端目录')).toHaveTextContent('dir "great-zotero-bridge.py"')
  fireEvent.click(screen.getByRole('button', { name: '生成配对码' }))
  await screen.findByText('one-use-pair-code')
  expect(screen.getByLabelText('配对命令')).toHaveTextContent('python "great-zotero-bridge.py"')
  fireEvent.change(screen.getByLabelText('命令行窗口'), { target: { value: 'powershell' } })
  expect(screen.getByLabelText('配对命令')).toHaveTextContent("python 'great-zotero-bridge.py'")
})

test('device test failures keep the pairing available for retry rather than reporting success', async () => {
  const { state, fetcher } = fixture(), done = vi.fn()
  state.status = 'paired'; state.online = true; state.testFails = true
  renderManual({ onConnected: done })
  await prepare(); fireEvent.click(screen.getByRole('button', { name: '生成配对码' })); await screen.findByText('one-use-pair-code')
  fireEvent.click(screen.getByRole('button', { name: '下一步：检测连接' })); fireEvent.click(screen.getByRole('button', { name: '检测本机连接' }))
  expect(await screen.findByText('Zotero 本地通信尚未开启。')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '完成连接' })).not.toBeInTheDocument()
  expect(done).not.toHaveBeenCalled()
  state.testFails = false
  fireEvent.click(screen.getByRole('button', { name: '检测本机连接' }))
  expect(await screen.findByText('这台电脑已连接')).toBeInTheDocument()
  expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/pairings'))).toHaveLength(1)
})

test('regenerated codes use the new receipt and copied commands never include a secret', async () => {
  const { fetcher } = fixture()
  const clipboard = { writeText: vi.fn(async (_value: string) => {}) }
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: clipboard })
  renderManual()
  await prepare(); fireEvent.click(screen.getByRole('button', { name: '生成配对码' })); await screen.findByText('one-use-pair-code')
  fireEvent.change(screen.getByLabelText('命令行窗口'), { target: { value: 'powershell' } })
  expect(clipboard.writeText).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '复制配对命令' }))
  await waitFor(() => expect(clipboard.writeText).toHaveBeenCalledOnce())
  expect(clipboard.writeText.mock.calls[0][0]).not.toContain('one-use-pair-code')
  expect(clipboard.writeText.mock.calls[0][0]).toContain("'C:\\Users\\研究者'' $(unsafe)\\Zotero\\storage'")
  fireEvent.click(screen.getByRole('button', { name: '重新生成配对码' }))
  await waitFor(() => expect(screen.getByLabelText('配对命令')).toHaveTextContent('zotero-device-pair-2.json'))
  fireEvent.click(screen.getByRole('button', { name: '下一步：检测连接' })); fireEvent.click(screen.getByRole('button', { name: '检测本机连接' }))
  await screen.findByText(/尚未完成配对/)
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/pairings/pair-2'))).toBe(true)
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/pairings/pair-1'))).toBe(false)
})

test('an already-paired device can be verified after its original one-time code expires', async () => {
  const { state } = fixture()
  state.status = 'paired'; state.online = true; state.expires = 0
  renderManual()
  await prepare(); fireEvent.click(screen.getByRole('button', { name: '生成配对码' }))
  await screen.findByText(/配对码已过期。若已完成配对/)
  fireEvent.click(screen.getByRole('button', { name: '下一步：检测连接' })); fireEvent.click(screen.getByRole('button', { name: '检测本机连接' }))
  expect(await screen.findByText('这台电脑已连接')).toBeInTheDocument()
})

test('editing preparation discards the old code so a changed library cannot use stale authorization', async () => {
  const { fetcher } = fixture()
  renderManual()
  await prepare(); fireEvent.click(screen.getByRole('button', { name: '生成配对码' })); await screen.findByText('one-use-pair-code')
  fireEvent.click(screen.getByRole('button', { name: '返回准备步骤' }))
  fireEvent.change(screen.getByLabelText('设备文献库 ID'), { target: { value: '42' } })
  fireEvent.click(screen.getByRole('button', { name: '下一步：配对电脑' }))
  expect(screen.queryByText('one-use-pair-code')).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '下一步：检测连接' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '生成配对码' }))
  await screen.findByText('one-use-pair-code')
  const calls = fetcher.mock.calls.filter(([url]) => url.endsWith('/pairings'))
  expect(calls).toHaveLength(2)
  expect(JSON.parse(calls[1][1]!.body as string).library_id).toBe('42')
})
