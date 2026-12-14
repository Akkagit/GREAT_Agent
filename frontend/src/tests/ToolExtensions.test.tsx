import { afterEach, expect, test, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { selectOption } from './selectOption'
import { MCPServices } from '../components/MCPServices'
import { ZoteroSyncPanel } from '../components/ZoteroSyncPanel'
import { extensionsApi } from '../api/toolExtensions'

afterEach(() => { cleanup(); vi.restoreAllMocks() })
test('MCP only offers configured tools and displays inert results', async () => {
  vi.spyOn(extensionsApi, 'mcpList').mockResolvedValue({ can_manage: true, items: [{ id: 'm', name: 'Academic MCP', endpoint: 'https://example.com/mcp', allowed: ['search'], enabled: true }] })
  vi.spyOn(extensionsApi, 'mcpDiscover').mockResolvedValue({ items: [{ name: 'search', description: 'Read metadata', inputSchema: {} }, { name: 'delete_item', description: '', inputSchema: {} }], allowed: ['search'] })
  const call = vi.spyOn(extensionsApi, 'mcpCall').mockResolvedValue({ text: '<script>inert</script>', truncated: false, notice: 'External data' })
  const user = userEvent.setup()
  render(<MCPServices />)
  await selectOption(user, 'MCP 连接', 'Academic MCP')
  await user.click(screen.getByRole('button', { name: '发现工具' }))
  await selectOption(user, 'MCP 工具', 'search')
  fireEvent.change(screen.getByRole('textbox', { name: 'MCP 工具参数' }), { target: { value: '{"q":"GNSS"}' } })
  await user.click(screen.getByRole('button', { name: '调用读取工具' }))
  await waitFor(() => expect(call).toHaveBeenCalledWith('m', 'search', { q: 'GNSS' }))
  expect(await screen.findByLabelText('MCP 工具结果')).toHaveTextContent('<script>inert</script>')
  expect(document.querySelector('script')).toBeNull()
})

test('synchronization applies only the explicitly confirmed change plan', async () => {
  vi.spyOn(extensionsApi, 'syncCheck').mockResolvedValue({ items: [{ attachment_key: 'PDF12345', title: 'paper.pdf', status: 'changed', old_version: 1, remote_version: 2, plan_id: 'plan' }], total: 1, start: 0, limit: 10, notice: '' })
  const apply = vi.spyOn(extensionsApi, 'syncApply').mockResolvedValue({ document: { id: 'new' }, job: { status: 'queued' }, duplicate: false } as never)
  const imported = vi.fn(), user = userEvent.setup()
  render(<ZoteroSyncPanel connection="c" baseId="b" onImported={imported} />)
  await user.click(screen.getByRole('button', { name: '检查已导入文献更新' }))
  await user.click(await screen.findByRole('button', { name: '应用更新' }))
  expect(apply).not.toHaveBeenCalled()
  const buttons = screen.getAllByRole('button', { name: '应用更新' })
  await user.click(buttons[buttons.length - 1])
  await waitFor(() => expect(apply).toHaveBeenCalledWith('c', 'plan'))
  expect(imported).toHaveBeenCalledOnce()
})
