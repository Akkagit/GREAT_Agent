import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { ConnectorCenter } from '../components/ConnectorCenter'
import { ToolServicesHome } from '../components/ToolServicesHome'
import { connectorLaunchUrl, connectorsApi, type ConnectorInstaller } from '../api/connectors'
import { StrictMode } from 'react'

vi.mock('../components/ZoteroBrowser', () => ({ ZoteroBrowser: (props: { initialConnectionId: string; sourceId: string; baseId: string; canManage: boolean }) => <div aria-label="文献浏览参数">{JSON.stringify(props)}</div> }))
const requestId = '11111111-1111-4111-8111-111111111111'
const authId = '22222222-2222-4222-8222-222222222222'
const device = { device_id: 'device-a', name: '研究笔记本', status: 'active', last_seen: Date.now() / 1000, online: true, platform: 'windows', version: '1.0.0' }
const service = { id: 'service-a', name: 'Zotero', device_id: 'device-a', provider_id: 'great-zotero', enabled: true, status: 'ready', legacy_connection_id: 'connection-a', source_id: 'source-a', scope: { library_type: 'users', library_id: '0', collection_key: '' }, checked_at: Date.now() / 1000 }

beforeEach(() => { window.history.replaceState({}, '', '/'); vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {}) })
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); window.history.replaceState({}, '', '/') })
function fixture() {
  const state = {
    devices: [{ ...device }], services: [{ ...service }], installer: true, admin: false,
    installerMetadata: {} as Omit<Partial<ConnectorInstaller>, 'available'>,
    auth: { request_id: authId, name: '新的笔记本', user_code: 'ABCD-EFGH', status: 'pending', expires_at: Date.now() / 1000 + 600 },
    lookupError: false, addError: false, additions: 0,
  }
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    const path = url.replace(/^.*\/api\/v1/, '')
    if (path === '/auth/me') return Response.json({ username: 'researcher' })
    if (path === '/connectors/devices') return Response.json({ items: state.devices })
    if (path === '/service-instances' && init?.method !== 'POST') return Response.json({ items: state.services })
    if (path === '/service-catalog') return Response.json({ items: [{ provider_id: 'great-zotero', name: 'Zotero', version: '1.0.0', allowed_tools: [] }] })
    if (path === '/connectors/client/windows/status') return Response.json({ available: state.installer, version: '1.0.0', ...state.installerMetadata })
    if (path === '/tool-services/zotero/connections') return Response.json({ items: [], can_manage_local: state.admin })
    if (path === '/connectors/authorizations/lookup') return state.lookupError ? Response.json({ detail: { code: 'authorization_expired', message: '短码已过期，请在助手中获取新码。' } }, { status: 410 }) : Response.json(state.auth)
    if (path === `/connectors/authorizations/${authId}`) return Response.json(state.auth)
    if (path.endsWith('/approve')) { state.auth.status = 'approved'; return Response.json(state.auth) }
    if (path.endsWith('/reject')) { state.auth.status = 'rejected'; return Response.json(state.auth) }
    if (path === '/connectors/requests') return Response.json({ request_id: requestId, expires_at: Date.now() / 1000 + 600, status: 'pending' })
    if (path === `/connectors/requests/${requestId}`) return Response.json({ request_id: requestId, expires_at: Date.now() / 1000 + 600, status: 'completed', device_id: 'device-a' })
    if (path === '/connectors/devices/device-a' && init?.method === 'PATCH') { state.devices[0].status = JSON.parse(init.body as string).status; return Response.json(state.devices[0]) }
    if (path === '/connectors/devices/device-a' && init?.method === 'DELETE') { state.devices[0].status = 'revoked'; return Response.json({ revoked: true }) }
    if (path === '/service-instances' && init?.method === 'POST') {
      state.additions++
      if (state.addError) return Response.json({ detail: { code: 'temporary', message: '网络暂时不可用，请重试。' } }, { status: 503 })
      state.services = [{ ...service, status: 'pending_local' }]; return Response.json(state.services[0])
    }
    if (path === '/service-instances/service-a/test') return Response.json({ job_id: 'job-a', status: 'succeeded' })
    if (path === '/service-instances/service-a' && init?.method === 'PATCH') { state.services[0].enabled = JSON.parse(init.body as string).enabled; return Response.json(state.services[0]) }
    if (path === '/knowledge/bases') return Response.json({ items: [{ id: 'private', name: '我的论文', visibility: 'private', can_manage: true }, { id: 'shared', name: '团队论文', visibility: 'shared', can_manage: true }, { id: 'readonly', name: '只读库', visibility: 'shared', can_manage: false }] })
    if (path === '/knowledge/parsers') return Response.json({ items: [{ id: 'pdfplumber', label: 'PDF', available: true }] })
    throw new Error('Unexpected API ' + path + ' ' + init?.method)
  })
  vi.stubGlobal('fetch', fetcher)
  return { state, fetcher }
}

test('ready connections continue refreshing and refresh immediately on window focus', async () => {
  const { state } = fixture()
  const timers = vi.spyOn(globalThis, 'setTimeout')
  render(<ConnectorCenter />)
  await screen.findByText('已连接')
  expect(timers).toHaveBeenCalledWith(expect.any(Function), 10000)
  state.devices[0].online = false
  fireEvent(window, new Event('focus'))
  expect(await screen.findByText('设备离线')).toBeInTheDocument()
})

test('expired device and provider timestamps never remain green', async () => {
  const { state } = fixture()
  state.devices[0].last_seen = Date.now() / 1000 - 46
  render(<ConnectorCenter />)
  expect(await screen.findByText('设备离线')).toBeInTheDocument()
  expect(screen.queryByText('已连接')).not.toBeInTheDocument()
  state.devices[0].last_seen = Date.now() / 1000
  state.services[0].checked_at = Date.now() / 1000 - 61
  fireEvent(window, new Event('focus'))
  expect(await screen.findByText('等待状态更新')).toBeInTheDocument()
})
async function lookup() {
  fireEvent.click(await screen.findByRole('button', { name: '手动绑定电脑' }))
  fireEvent.change(screen.getByLabelText('助手配对码'), { target: { value: 'ABCD-EFGH' } })
  fireEvent.click(screen.getByRole('button', { name: '核对设备' }))
  await screen.findByText('新的笔记本')
}

test('default tools entry restores services and separates device reachability from source health', async () => {
  const { fetcher } = fixture()
  render(<ToolServicesHome />)
  expect(await screen.findByText('已连接')).toBeInTheDocument()
  expect(screen.queryByText('你的文献在哪里？')).not.toBeInTheDocument()
  expect(screen.queryByText('这台电脑已连接')).not.toBeInTheDocument()
  expect(screen.queryByText('已启用')).not.toBeInTheDocument()
  expect(fetcher.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false)
  fireEvent.click(screen.getByRole('button', { name: '浏览资料' }))
  expect(await screen.findByLabelText('文献浏览参数')).toHaveTextContent('connection-a')
  expect(screen.getByLabelText('文献浏览参数')).toHaveTextContent('source-a')
  expect(screen.getByRole('link', { name: '前往科研工作区' })).toHaveAttribute('href', '?workspace=research')
})

test('offline existing device never presents repackaging as recovery', async () => {
  const { state, fetcher } = fixture(); state.devices[0].online = false
  render(<ConnectorCenter />)
  expect(await screen.findByText('设备离线')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '浏览资料' })).toBeDisabled()
  expect(screen.getByText(/请在“研究笔记本”上打开 GREAT/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '打开 GREAT 连接助手' }))
  await waitFor(() => expect(HTMLAnchorElement.prototype.click).toHaveBeenCalledOnce())
  expect(window.location.search).toContain('connector_request=')
  expect(fetcher.mock.calls.some(([url]) => url.includes('/tool-bridge/'))).toBe(false)
  expect(screen.queryByRole('button', { name: /下载连接包/ })).not.toBeInTheDocument()
})

test('project-verified installer explains Windows publisher status beside the first-install download', async () => {
  const { state, fetcher } = fixture()
  state.installerMetadata = { trust_profile: 'project-key', authenticode_verified: false, sha256: 'a'.repeat(64),
    publisher_notice: '安装包已通过项目发布签名和 SHA-256 校验；Windows 发布者身份未验证。' }
  render(<ConnectorCenter />)
  const download = await screen.findByRole('link', { name: '下载 Windows 版' })
  expect(download).toHaveAttribute('href', '/api/v1/connectors/client/windows')
  expect(download).toHaveAccessibleDescription('由 GREAT 发布校验，尚无 Windows 发布者验证；首次安装或运行时 Windows 可能提示。安装一次后，恢复连接无需重装。')
  expect(screen.queryByText(/已通过 GREAT 发布校验和 Windows 发布者验证/)).not.toBeInTheDocument()
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/client/windows'))).toBe(false)
  expect(fetcher.mock.calls.some(([, init]) => init?.method !== 'GET')).toBe(false)
})

test('only explicit matching Windows verification metadata permits the verified-publisher message', async () => {
  const { state } = fixture()
  state.installerMetadata = { trust_profile: 'authenticode', authenticode_verified: true }
  render(<ConnectorCenter />)
  const download = await screen.findByRole('link', { name: '下载 Windows 版' })
  expect(download).toHaveAccessibleDescription('已通过 GREAT 发布校验和 Windows 发布者验证。安装一次后，恢复连接无需重装。')
})

test.each([
  {}, { authenticode_verified: true }, { trust_profile: 'authenticode' as const },
  { trust_profile: 'project-key' as const, authenticode_verified: true },
])('incomplete or inconsistent installer metadata never implies Windows publisher trust: %j', async metadata => {
  const { state } = fixture(); state.installerMetadata = metadata
  render(<ConnectorCenter />)
  const download = await screen.findByRole('link', { name: '下载 Windows 版' })
  expect(download).toHaveAccessibleDescription(/可能.*提示/)
  expect(screen.queryByText(/已通过 GREAT 发布校验和 Windows 发布者验证/)).not.toBeInTheDocument()
})

test('unpublished installer never shows a download or trust claim even if metadata is present', async () => {
  const { state } = fixture(); state.installer = false
  state.installerMetadata = { trust_profile: 'authenticode', authenticode_verified: true }
  render(<ConnectorCenter />)
  expect(await screen.findByText(/Windows 安装程序暂未发布/)).toBeInTheDocument()
  expect(screen.queryByRole('link', { name: '下载 Windows 版' })).not.toBeInTheDocument()
  expect(screen.queryByText(/已通过 GREAT 发布校验/)).not.toBeInTheDocument()
})

test('manual lookup is not approval and requires explicit confirmation', async () => {
  const { fetcher } = fixture()
  render(<ConnectorCenter />)
  await lookup()
  expect(screen.getByText('researcher')).toBeInTheDocument()
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/approve'))).toBe(false)
  expect(screen.getByRole('button', { name: '确认绑定' })).toBeDisabled()
  fireEvent.click(screen.getByRole('checkbox', { name: /这是我发起的连接/ }))
  fireEvent.click(screen.getByRole('button', { name: '确认绑定' }))
  expect(await screen.findByText('网页已批准，等待助手完成绑定。')).toBeInTheDocument()
  const post = fetcher.mock.calls.find(([url]) => url.endsWith('/approve'))!
  expect(post[1]?.method).toBe('POST')
  expect(JSON.parse(post[1]?.body as string)).toEqual({})
  expect(window.location.search).toContain('connector_authorization=')
})

test('authorization URL reload reads status without approving', async () => {
  const { fetcher } = fixture()
  window.history.replaceState({}, '', `/?connector_authorization=${authId}`)
  render(<ConnectorCenter />)
  expect(await screen.findByText('新的笔记本')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '确认绑定' })).toBeDisabled()
  expect(fetcher.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false)
})

test('request URL reload resolves the existing device without new pairing or download', async () => {
  const { fetcher } = fixture()
  window.history.replaceState({}, '', `/?connector_request=${requestId}`)
  render(<ConnectorCenter />)
  expect(await screen.findByText(/助手已响应。绑定设备不一定/)).toBeInTheDocument()
  expect(fetcher.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false)
  expect(HTMLAnchorElement.prototype.click).not.toHaveBeenCalled()
})

test.each(['/?connector_code=ABCD-EFGH', '/#connector_code=ABCD-EFGH'])('assistant URL survives StrictMode without implicit approval: %s', async location => {
  const { fetcher } = fixture()
  window.history.replaceState({}, '', location)
  render(<StrictMode><ConnectorCenter /></StrictMode>)
  expect(await screen.findByText('新的笔记本')).toBeInTheDocument()
  expect(await screen.findByText('已连接')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '确认绑定' })).toBeDisabled()
  expect(window.location.search).not.toContain('connector_code')
  expect(window.location.hash).not.toContain('connector_code')
  expect(window.location.search).toContain('connector_authorization')
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/approve'))).toBe(false)
})

test('approved service with waiting health is not shown as connected', async () => {
  const { state } = fixture()
  Object.assign(state.services[0], { health: 'waiting_zotero', error_code: 'ZOTERO_UNAVAILABLE' })
  render(<ConnectorCenter />)
  expect(await screen.findByText('等待 Zotero')).toBeInTheDocument()
  expect(screen.queryByText('已连接')).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '浏览资料' })).toBeDisabled()
})

test('service checks follow backend job state until completed', async () => {
  const { fetcher } = fixture(), original = fetcher.getMockImplementation()!
  fetcher.mockImplementation(async (url, init) => {
    if (url.endsWith('/service-a/test')) return Response.json({ job_id: 'job-a', state: 'queued' })
    if (url.endsWith('/tool-jobs/job-a')) return Response.json({ job_id: 'job-a', state: 'succeeded' })
    return original(url, init)
  })
  render(<ConnectorCenter />)
  fireEvent.click(await screen.findByRole('button', { name: /管理服务/ }))
  fireEvent.click(await screen.findByRole('menuitem', { name: '检测服务' }))
  await waitFor(() => expect(fetcher.mock.calls.some(([url]) => url.endsWith('/tool-jobs/job-a'))).toBe(true), { timeout: 4000 })
  await waitFor(() => expect(screen.queryByText('正在检测…')).toBeNull())
  fireEvent.click(screen.getByRole('button', { name: /管理服务/ }))
  expect(await screen.findByRole('menuitem', { name: '检测服务' })).not.toHaveAttribute('aria-disabled', 'true')
})

test('adding an already configured Zotero scope reuses the existing service', async () => {
  const { fetcher } = fixture(); render(<ConnectorCenter />)
  const add = await screen.findByRole('button', { name: '添加 Zotero' }); await waitFor(() => expect(add).toBeEnabled())
  fireEvent.click(add)
  fireEvent.click(screen.getByRole('button', { name: '添加并等待本机确认' }))
  expect(await screen.findByText(/这台设备已经添加了相同范围的 Zotero/)).toBeInTheDocument()
  expect(fetcher.mock.calls.some(([url, init]) => url.endsWith('/service-instances') && init?.method === 'POST')).toBe(false)
})

test('rejecting an authorization posts reject and never activates it', async () => {
  const { fetcher } = fixture()
  render(<ConnectorCenter />); await lookup()
  fireEvent.click(screen.getByRole('button', { name: '拒绝请求' }))
  expect(await screen.findByText('已拒绝此次绑定。')).toBeInTheDocument()
  expect(fetcher.mock.calls.some(([url, init]) => url.endsWith('/reject') && init?.method === 'POST')).toBe(true)
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/approve'))).toBe(false)
})

test('expired short code and unavailable installer do not demand another download', async () => {
  const { state, fetcher } = fixture(); state.auth.expires_at = Date.now() / 1000 - 1; state.installer = false
  render(<ConnectorCenter />); await lookup()
  expect(screen.getByText(/配对码已过期。请在助手中获取新码/)).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '确认绑定' })).not.toBeInTheDocument()
  expect(screen.queryByRole('link', { name: '下载 Windows 版' })).not.toBeInTheDocument()
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/client/windows'))).toBe(false)
})

test('backend structured errors retain their user-visible message', async () => {
  const { state } = fixture(); state.lookupError = true
  render(<ConnectorCenter />)
  fireEvent.click(await screen.findByRole('button', { name: '手动绑定电脑' }))
  fireEvent.change(screen.getByLabelText('助手配对码'), { target: { value: 'ABCDEFGH' } })
  fireEvent.click(screen.getByRole('button', { name: '核对设备' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('短码已过期，请在助手中获取新码。')
})

test('adding bundled Zotero waits for local scope approval and reuses a failed request id', async () => {
  const { state, fetcher } = fixture(); state.services = []; state.addError = true
  render(<ConnectorCenter />)
  const add = await screen.findByRole('button', { name: '添加 Zotero' }); await waitFor(() => expect(add).toBeEnabled())
  fireEvent.click(add)
  const submit = screen.getByRole('button', { name: '添加并等待本机确认' })
  fireEvent.click(submit)
  expect(await screen.findByText('网络暂时不可用，请重试。')).toBeInTheDocument()
  state.addError = false
  fireEvent.click(submit)
  expect(await screen.findByText('等待本机授权')).toBeInTheDocument()
  const calls = fetcher.mock.calls.filter(([url, init]) => url.endsWith('/service-instances') && init?.method === 'POST')
  expect(calls).toHaveLength(2)
  expect(JSON.parse(calls[0][1]!.body as string)).toEqual(JSON.parse(calls[1][1]!.body as string))
  expect(JSON.parse(calls[0][1]!.body as string)).toMatchObject({ device_id: 'device-a', provider_id: 'great-zotero', scope: { library_type: 'users', library_id: '0', collection_key: '' } })
  expect(fetcher.mock.calls.some(([url]) => url.includes('/device/services/') || url.includes('/client/windows') && !url.endsWith('/status'))).toBe(false)
})

async function deviceAction(label: string) {
  fireEvent.click(screen.getByRole('button', { name: '管理设备 研究笔记本' }))
  fireEvent.click(await screen.findByRole('menuitem', { name: label }))
}

test('services and devices share one view, with opt-in confirmation before revoking a device', async () => {
  const { fetcher } = fixture()
  render(<ConnectorCenter />)
  await screen.findByText('已连接')
  expect(screen.getByRole('region', { name: '我的设备' })).toBeVisible()
  expect(screen.getByRole('region', { name: '资料与服务' })).toBeVisible()
  expect(screen.getByRole('button', { name: '其他连接方式' })).toHaveAttribute('aria-expanded', 'false')
  expect(screen.queryByRole('button', { name: 'Zotero 云端' })).toBeNull()
  await deviceAction('撤销授权')
  const confirm = await screen.findByRole('dialog')
  expect(fetcher.mock.calls.some(([, init]) => init?.method === 'DELETE')).toBe(false)
  fireEvent.click(within(confirm).getByRole('button', { name: '撤销授权' }))
  await waitFor(() => expect(screen.queryByRole('button', { name: /管理设备/ })).toBeNull())
  expect(fetcher.mock.calls.filter(([, init]) => init?.method === 'DELETE')).toHaveLength(1)
})

test('pausing and restoring a device keeps its binding and does not pair again', async () => {
  const { fetcher } = fixture()
  render(<ConnectorCenter />)
  await screen.findByText('已连接')
  await deviceAction('暂停设备')
  expect(await screen.findByText('已暂停')).toBeInTheDocument()
  await deviceAction('恢复设备')
  expect(await screen.findByText('在线')).toBeInTheDocument()
  const calls = fetcher.mock.calls.filter(([url, init]) => url.endsWith('/devices/device-a') && init?.method === 'PATCH')
  expect(calls.map(([, init]) => JSON.parse(init!.body as string).status)).toEqual(['paused', 'active'])
  expect(fetcher.mock.calls.some(([url]) => url.includes('/authorizations'))).toBe(false)
})

test('an older refresh cannot overwrite a newly paused device', async () => {
  const { fetcher } = fixture(), original = fetcher.getMockImplementation()!
  let delay = false, resolve!: (response: Response) => void
  fetcher.mockImplementation(async (url, init) => {
    if (url.endsWith('/connectors/devices') && delay) { delay = false; return new Promise<Response>(done => { resolve = done }) }
    return original(url, init)
  })
  render(<ConnectorCenter />); await screen.findByText('已连接')
  delay = true; fireEvent.click(screen.getByRole('button', { name: '刷新状态' }))
  await deviceAction('暂停设备')
  expect(await screen.findByText('已暂停')).toBeInTheDocument()
  resolve(Response.json({ items: [device] }))
  fireEvent.click(screen.getByRole('button', { name: /管理设备/ }))
  expect(await screen.findByRole('menuitem', { name: '恢复设备' })).not.toHaveAttribute('aria-disabled', 'true')
  expect(screen.queryByText('在线')).not.toBeInTheDocument()
})

test('advanced host configuration remains hidden from members', async () => {
  fixture(); render(<ConnectorCenter />)
  await screen.findByText('已连接')
  fireEvent.click(screen.getByRole('button', { name: '其他连接方式' }))
  expect(screen.getByRole('button', { name: 'Zotero 云端' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '远程 MCP 服务' })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '后台主机来源' })).not.toBeInTheDocument()
})

test('source browser requires explicit target selection and does not default to sharing', async () => {
  fixture(); render(<ConnectorCenter />)
  fireEvent.click(await screen.findByRole('button', { name: '浏览资料' }))
  const dialog = screen.getByRole('dialog')
  expect(within(dialog).getByLabelText('文献浏览参数')).toHaveTextContent('"canManage":false')
  fireEvent.click(within(dialog).getByRole('button', { name: '加入文献库' }))
  const select = await within(dialog).findByRole('combobox', { name: '目标文献库' })
  fireEvent.mouseDown(select)
  expect(await screen.findByText('我的论文 · 仅自己可见')).toBeInTheDocument()
  expect(screen.queryByText(/只读库/)).not.toBeInTheDocument()
  expect(within(dialog).getByLabelText('文献浏览参数')).toHaveTextContent('"baseId":""')
  fireEvent.click(screen.getByText('我的论文 · 仅自己可见'))
  await waitFor(() => expect(within(dialog).getByLabelText('文献浏览参数')).toHaveTextContent('"baseId":"private"'))
})

test('protocol launch only accepts an opaque UUID and source import defaults remain explicit', async () => {
  expect(connectorLaunchUrl(requestId)).toBe(`great-assistant://connector/open?request_id=${requestId}`)
  expect(() => connectorLaunchUrl('https://untrusted.example/?command=run')).toThrow()
  const fetcher = vi.fn(async () => Response.json({ operation_id: 'import-a', state: 'succeeded', result: { document: { id: 'doc' } } }))
  vi.stubGlobal('fetch', fetcher)
  await connectorsApi.importPdf('source-a', 'private', 'PDF12345', 'pdfplumber', { expected_version: 3 }, false)
  const [url, init] = (fetcher.mock.calls as unknown as [string, RequestInit][])[0]
  expect(url).toContain('/sources/source-a/imports')
  expect(JSON.parse(init.body as string)).toMatchObject({ publish_to_shared_library: false, expected_version: 3 })
})
