import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { AdminModels } from '../pages/AdminModels'
import { AdminUsage } from '../pages/AdminUsage'
import { ChatPanel } from '../components/ChatPanel'
import { useConversationControls } from '../components/useConversationControls'
import { cloudModelSelection } from '../components/cloudModelSelection'

const row = {
  id: 'glm', display_name: 'GLM', model_name: 'glm-4.7', provider: 'Provider', base_url: 'https://provider.example/v1',
  enabled: true, is_default: true, has_api_key: true, api_key_tail: '****1234', modules: ['knowledge'],
  response_format: 'json_object', thinking: null, max_tokens: 1024, sort_order: 1, connect_timeout_seconds: 10,
  read_timeout_seconds: 120, request_timeout_seconds: 180, last_test_status: 'ok', version: 4,
}
const fixture = {
  items: [row, { ...row, id: 'other', display_name: 'Second', is_default: false }, { ...row, id: 'off', display_name: 'Paused', is_default: false, enabled: false }],
  service: { enabled: true, version: 7 }, audit_recent: [],
}
const root = '/api/v1/admin/models'
const reply = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status })
function server(status = 200) {
  const writes: { path: string; method: string; data: Record<string, unknown> }[] = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    if (init?.method === 'GET') return reply(fixture)
    writes.push({ path: String(input), method: init?.method ?? '', data: JSON.parse(String(init?.body ?? '{}')) })
    return reply({ ok: true, message: '模型连接成功。', latency_ms: 12 }, status)
  })
  return writes
}
afterEach(() => vi.restoreAllMocks())

it('lists profiles inside the admin shell and keeps default at the right edge', async () => {
  server()
  const onPage = vi.fn()
  render(<AdminUsage page="models" onPage={onPage} onBack={() => {}}/>)
  await screen.findByText('Second')
  const rows = screen.getAllByRole('row').slice(1)
  expect(rows.map(r => Array.from(r.querySelectorAll('td:last-child .cm-actions > *'), el => el.textContent))).toEqual([
    ['测试','编辑','暂停','删除','当前默认'], ['测试','编辑','暂停','删除','设为默认'], ['测试','编辑','启用','删除','—'],
  ])
  fireEvent.change(screen.getByLabelText('状态筛选'), { target: { value: 'off' } })
  expect(screen.queryByText('Second')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '调用概览' }))
  expect(onPage).toHaveBeenCalledWith('usage')
})

function fill(name: string, value: string) {
  fireEvent.change(screen.getByLabelText(name), { target: { value } })
}
function submit() {
  fill('管理员当前密码', 'mock-password')
  fireEvent.submit(screen.getByLabelText('管理员当前密码').closest('form')!)
}
it('validates public URLs, tests a draft without the password and saves with reauthentication', async () => {
  const writes = server()
  render(<AdminModels/>)
  fireEvent.click(await screen.findByRole('button', { name: /新增云端模型/ }))
  fill('模型 ID', 'added'); fill('服务商', 'Example'); fill('显示名称', 'Example'); fill('上游模型名', 'test')
  fill('API Key', 'mock-key'); fill('公网 HTTPS Base URL', 'https://127.0.0.1')
  submit()
  expect(writes).toHaveLength(0)
  fill('公网 HTTPS Base URL', 'https://example.com/v1')
  fireEvent.click(screen.getByRole('button', { name: '测试连接' }))
  await screen.findByText(/模型连接成功/)
  expect(writes[0].path).toBe(root + '/test-draft')
  expect(writes[0].data).not.toHaveProperty('current_password')
  submit()
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(writes[1]).toMatchObject({ path: root, method: 'POST', data: { current_password: 'mock-password', id: 'added', api_key: 'mock-key' } })
})

it.each([
  ['编辑', '/glm', 'PATCH', 4], ['暂停', '/glm/enabled', 'PATCH', 4], ['启用', '/off/enabled', 'PATCH', 4],
  ['设为默认', '/other/default', 'POST', 4], ['删除', '/glm/delete', 'POST', 4], ['暂停全部云端模型', '/service', 'PATCH', 7],
] as const)('requires a password and expected version for %s', async (action, path, method, expected_version) => {
  const writes = server()
  render(<AdminModels/>)
  fireEvent.click((await screen.findAllByRole('button', { name: action }))[0])
  if (action === '编辑') {
    expect(screen.getByLabelText('模型 ID')).toHaveAttribute('readonly')
    expect(screen.getByLabelText('API Key')).toHaveValue('')
    fill('显示名称', 'Renamed')
  }
  submit()
  await waitFor(() => expect(writes).toHaveLength(1))
  expect(writes[0]).toMatchObject({ path: root + path, method, data: { expected_version, current_password: 'mock-password' } })
  if (action === '编辑') expect(writes[0].data).toMatchObject({ display_name: 'Renamed', api_key: '' })
  if (path.endsWith('enabled') || path === '/service') expect(writes[0].data.enabled).toBe(action === '启用')
})

it.each([[401, '管理员当前密码不正确。'], [409, '配置已更新，请刷新后重试。']] as const)('keeps the dialog open on %i', async (code, text) => {
  server(code)
  render(<AdminModels/>)
  fireEvent.click(await screen.findByRole('button', { name: '暂停全部云端模型' }))
  submit()
  expect(await within(screen.getByRole('dialog')).findByText(text)).toBeInTheDocument()
})

it('blocks button and keyboard submission while paused and handles unavailable session IDs', async () => {
  const send = vi.fn()
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(reply({ service_enabled: false, items: [] }))
  function Panel() {
    const controls = useConversationControls()
    return <ChatPanel controls={controls} busy={false} onSend={send} messages={[]}/>
  }
  render(<Panel/>)
  await screen.findByText(/管理员已暂时停用全部云端模型服务/)
  fill('Message', 'test')
  expect(screen.getByRole('button', { name: '发送' })).toBeDisabled()
  fireEvent.submit(screen.getByLabelText('Message').closest('form')!)
  expect(send).not.toHaveBeenCalled()
  const items = [{ id: 'other', configured: true }]
  expect(cloudModelSelection(items, 'deleted', true).warning).toMatch(/重新选择/)
  expect(cloudModelSelection(items, 'default', true).selected?.id).toBe('other')
  expect(cloudModelSelection([], 'default', true).warning).toMatch(/暂无可用/)
})
