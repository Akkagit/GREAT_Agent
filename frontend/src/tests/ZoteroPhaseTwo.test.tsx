import { afterEach, expect, test, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ZoteroReportSave } from '../components/ZoteroReportSave'
import { ZoteroNotesPanel } from '../components/ZoteroNotesPanel'
import { toolsApi } from '../api/tools'
import { knowledgeApi } from '../api/knowledge'
import { selectOption } from './selectOption'
import userEvent from '@testing-library/user-event'

afterEach(() => { cleanup(); vi.restoreAllMocks() })
test('report writing requires selecting target, preview and explicit confirmation', async () => {
  vi.spyOn(toolsApi, 'connections').mockResolvedValue({ items: [{ id: 'c', name: 'Cloud', backend: 'web', enabled: true, write_enabled: true }] as never, can_manage_local: true })
  vi.spyOn(toolsApi, 'items').mockResolvedValue({ items: [{ key: 'ITEM1234', title: 'Target paper', item_type: 'journalArticle' }] as never, total: 1, start: 0 })
  const preview = vi.spyOn(toolsApi, 'previewNote').mockResolvedValue({ id: 'p', title: 'Target paper', text: 'Report text', library_type: 'users', library_id: '1', expires_in: 900 })
  const confirm = vi.spyOn(toolsApi, 'confirmNote').mockResolvedValue({ key: 'NOTE1234', duplicate: false })
  const user = userEvent.setup()
  render(<ZoteroReportSave text="Report text" />)
  await user.click(screen.getByRole('button', { name: '保存笔记到 Zotero 云端库' }))
  await selectOption(user, '报告写回连接', 'Cloud')
  await user.click(screen.getByRole('button', { name: '查找目标' }))
  await selectOption(user, '报告写回条目', 'Target paper')
  await user.click(screen.getByRole('button', { name: '预览报告笔记' }))
  expect(await screen.findByText('Report text')).toBeInTheDocument()
  expect(preview).toHaveBeenCalledWith('c', 'ITEM1234', 'Report text')
  expect(confirm).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '确认保存到 Zotero 云端库' }))
  await waitFor(() => expect(confirm).toHaveBeenCalledWith('p'))
  expect(await screen.findByText('报告笔记已保存。')).toBeInTheDocument()
})

test('private notes stay private until shared publication is confirmed', async () => {
  vi.spyOn(toolsApi, 'notes').mockResolvedValue({ preview_sha256: 'hash', item: { title: 'Paper' } as never, items: [{ key: 'NOTE1234', kind: 'user_note', text: 'Private idea', comment: '', page_label: '' }], total: 1, start: 0, notice: '' })
  vi.spyOn(knowledgeApi, 'listDocuments').mockResolvedValue({ items: [{ id: 'd', filename: 'paper.pdf', enabled: true }] as never })
  const publish = vi.spyOn(toolsApi, 'publishNotes').mockResolvedValue({ published: true })
  const user = userEvent.setup()
  render(<ZoteroNotesPanel canManage connection="c" item="ITEM1234" baseId="b" />)
  expect(await screen.findByText('Private idea')).toBeInTheDocument()
  expect(publish).not.toHaveBeenCalled()
  await selectOption(user, '笔记关联文献', 'paper.pdf')
  fireEvent.click(screen.getByRole('button', { name: '将本页笔记用于文献对话' }))
  expect(publish).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '确认共享' }))
  await waitFor(() => expect(publish).toHaveBeenCalledWith('c', 'ITEM1234', 'd', 0, '', 'hash'))
})
