import { LibraryCreate } from '../components/LibraryCreate'
import { toolsApi, type ZoteroItem } from '../api/tools'
import type { CreationSession, KnowledgeBase, KnowledgeDocument } from '../api/knowledge'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { KnowledgeWorkspace } from '../pages/KnowledgeWorkspace'
import { knowledgeApi } from '../api/knowledge'
import { knowledgeChatApi } from '../api/knowledgeChat'

afterEach(() => { vi.restoreAllMocks(); sessionStorage.clear() })

it('opens the private creation form only on request, requires PDF material, and cancels back to dialogue', async () => {
  vi.spyOn(knowledgeApi, 'listBases').mockResolvedValue({ items: [] })
  vi.spyOn(knowledgeChatApi, 'list').mockResolvedValue({ items: [] })
  vi.spyOn(knowledgeChatApi, 'models').mockResolvedValue({ items: [] })
  render(<KnowledgeWorkspace onLocationChange={() => {}} />)
  expect(screen.getByRole('tab', { name: '文献对话' })).toHaveAttribute('aria-selected', 'true')
  expect(screen.queryByLabelText('文献库名称')).toBeNull()
  const create = await screen.findByRole('button', { name: '新建文献库' })
  await waitFor(() => expect(create).toBeEnabled())
  fireEvent.click(create)
  expect(screen.getByRole('radio', { name: '共享' })).toBeDisabled()
  fireEvent.change(screen.getByLabelText('文献库名称'), { target: { value: 'PPP' } })
  fireEvent.click(screen.getByRole('button', { name: '继续' }))
  await screen.findByLabelText('选择本地文件')
  const form = within(screen.getByRole('region', { name: '文献库创建表单' }))
  expect(form.getByLabelText('文献库名称')).toHaveValue('PPP')
  expect(screen.getByRole('button', { name: '创建文献库' })).toBeDisabled()
  fireEvent.change(screen.getByLabelText('选择本地文件'), { target: { files: [new File(['%PDF'], 'one.pdf'), new File(['%PDF'], 'two.pdf')] } })
  expect(screen.getByText('one.pdf')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '移除 one.pdf' }))
  expect(screen.queryByText('one.pdf')).toBeNull()
  expect(screen.getByText('two.pdf')).toBeVisible()
  expect(screen.queryByRole('button', { name: '新建共享文献库' })).toBeNull()
  await waitFor(() => expect(form.getByRole('button', { name: '取消' })).toBeEnabled())
  fireEvent.click(form.getByRole('button', { name: '取消' }))
  await waitFor(() => expect(screen.queryByRole('region', { name: '文献库创建表单' })).toBeNull())
  expect(screen.getByRole('tab', { name: '文献对话' })).toHaveAttribute('aria-selected', 'true')
})
const base: KnowledgeBase = { id: 'base', name: '共享草稿', can_manage: true, visibility: 'shared', publication_status: 'draft', created_at: '' }
const empty: CreationSession = { id: 'session', status: 'open', items: [] }
function chooseFiles(names: string[]) {
  fireEvent.change(screen.getByLabelText('选择本地文件'), { target: { files: names.map(name => new File(['%PDF'], name, { type: 'application/pdf' })) } })
}
async function clickReadyCreate(name = '创建文献库') {
  // Antd's click guard uses innerLoading as well as native disabled. Wait for
  // both committed states before the next user action, not an animation delay.
  const button = await screen.findByRole('button', { name })
  await waitFor(() => {
    expect(button).toBeEnabled()
    expect(button).not.toHaveClass('ant-btn-loading')
  })
  fireEvent.click(button)
}
it('keeps the successful PDF and request identities through a failed sibling and a lost commit receipt', async () => {
  const created = vi.fn()
  vi.spyOn(knowledgeApi, 'startCreation').mockResolvedValue(empty)
  const attempts: string[] = []
  const stage = vi.spyOn(knowledgeApi, 'stageFile').mockImplementation(async (_session, id, file) => {
    if (file.name === 'B.pdf') { attempts.push(id); if (attempts.length === 1) throw new Error('接收失败') }
    return { ...empty, items: [{ id: 'item', request_id: id, filename: file.name, status: 'ready' }] }
  })
  const commit = vi.spyOn(knowledgeApi, 'commitCreation').mockRejectedValueOnce(new Error('响应中断')).mockResolvedValue({ base, items: [] })
  render(<LibraryCreate visibility="private" onCancel={() => {}} onCreated={created} />)
  fireEvent.change(screen.getByLabelText('文献库名称'), { target: { value: '研究资料' } })
  chooseFiles(['A.pdf','B.pdf'])
  fireEvent.click(screen.getByRole('button', { name: '创建文献库' }))
  const retry = await screen.findByRole('button', { name: '重试 B.pdf' })
  expect(screen.getByLabelText('文献库名称')).toBeDisabled()
  expect(commit).not.toHaveBeenCalled()
  await waitFor(() => expect(retry).toBeEnabled())
  fireEvent.click(retry)
  await clickReadyCreate()
  expect(await screen.findByText('响应中断')).toBeVisible()
  await clickReadyCreate()
  await waitFor(() => expect(created).toHaveBeenCalledWith(base))
  expect(stage.mock.calls.map(call => call[2].name)).toEqual(['A.pdf','B.pdf','B.pdf'])
  expect(attempts[0]).toEqual(attempts[1])
  expect(commit.mock.calls[0]).toEqual(commit.mock.calls[1])
})
it('creates from received PDFs after a sibling fails and selects the new library', async () => {
  workspaceData()
  vi.mocked(knowledgeApi.listBases).mockResolvedValue({ items: [] })
  vi.mocked(knowledgeApi.listDocuments).mockResolvedValue({ items: [] })
  vi.spyOn(knowledgeApi, 'startCreation').mockResolvedValue(empty)
  const stage = vi.spyOn(knowledgeApi, 'stageFile').mockImplementation(async (_session, requestId, file) => {
    if (file.name === 'failed.pdf') throw new Error('工具请求失败（502）')
    return {
      ...empty,
      items: [{ id: 'received', request_id: requestId, filename: file.name, status: 'ready' }],
    }
  })
  const personal = { ...base, id: 'personal', name: 'PPP 文献', visibility: 'private' as const }
  const commit = vi.spyOn(knowledgeApi, 'commitCreation')
    .mockRejectedValueOnce(new Error('提交响应中断'))
    .mockResolvedValue({ base: personal, items: [] })
  const changeLocation = vi.fn()

  render(<KnowledgeWorkspace onLocationChange={changeLocation} />)
  const newLibrary = await screen.findByRole('button', { name: '新建文献库' })
  await waitFor(() => expect(newLibrary).toBeEnabled())
  fireEvent.click(newLibrary)
  fireEvent.change(screen.getByLabelText('文献库名称'), { target: { value: personal.name } })
  fireEvent.click(screen.getByRole('button', { name: '继续' }))
  await screen.findByLabelText('选择本地文件')

  chooseFiles(['received.pdf', 'failed.pdf'])
  await clickReadyCreate()
  await screen.findByText('工具请求失败（502）')
  expect(commit).not.toHaveBeenCalled()

  await clickReadyCreate('仅用 1 份创建文献库')
  expect(await screen.findByText('提交响应中断')).toBeVisible()
  expect(screen.getByRole('button', { name: '重试 failed.pdf' })).toBeDisabled()
  await clickReadyCreate('仅用 1 份创建文献库')

  await waitFor(() => expect(changeLocation).toHaveBeenCalledWith(personal.id, undefined))
  expect(commit.mock.calls[0]).toEqual([empty.id, expect.any(String), [stage.mock.calls[0][1]]])
  expect(commit.mock.calls[1]).toEqual(commit.mock.calls[0])
  expect(stage.mock.calls.map(call => call[2].name)).toEqual(['received.pdf', 'failed.pdf'])
  expect(screen.queryByRole('region', { name: '文献库创建表单' })).toBeNull()
  fireEvent.mouseDown(screen.getByRole('combobox', { name: '当前知识库' }))
  expect(await screen.findByRole('option', { name: personal.name })).toBeInTheDocument()
})

it('removes a failed server item and cancels the remaining draft without committing a base', async () => {
  const cancel = vi.fn(), commit = vi.spyOn(knowledgeApi, 'commitCreation')
  vi.spyOn(knowledgeApi, 'startCreation').mockResolvedValue(empty)
  let requestId = ''
  vi.spyOn(knowledgeApi, 'stageFile').mockImplementation(async (_session, id) => { requestId = id; throw new Error('PDF 无效') })
  vi.spyOn(knowledgeApi, 'creation').mockImplementation(async () => ({ ...empty, items: [{ id: 'failed', filename: 'bad.pdf', status: 'failed', request_id: requestId }] }))
  const remove = vi.spyOn(knowledgeApi, 'removeItem').mockResolvedValue(empty)
  const close = vi.spyOn(knowledgeApi, 'cancelCreation').mockResolvedValue({ ...empty, status: 'cancelled' })
  render(<LibraryCreate visibility="private" onCancel={cancel} onCreated={() => {}} />)
  fireEvent.change(screen.getByLabelText('文献库名称'), { target: { value: '资料' } })
  chooseFiles(['bad.pdf'])
  fireEvent.click(screen.getByRole('button', { name: '创建文献库' }))
  await screen.findByRole('button', { name: '重试 bad.pdf' })
  fireEvent.click(screen.getByRole('button', { name: '移除 bad.pdf' }))
  await waitFor(() => expect(screen.queryByText('bad.pdf')).toBeNull())
  expect(remove).toHaveBeenCalledWith('session','failed')
  await waitFor(() => expect(screen.getByRole('button', { name: '取消' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '取消' }))
  await waitFor(() => expect(cancel).toHaveBeenCalledOnce())
  expect(close).toHaveBeenCalledWith('session')
  expect(commit).not.toHaveBeenCalled()
})
it('browses a local collection without downloading and stages only the explicitly selected PDF with its pinned instance', async () => {
  vi.spyOn(toolsApi, 'connections').mockResolvedValue({ can_manage_local: false, items: [
    { id:'bridge', name:'已配对设备', backend:'bridge', enabled:true, status:'connected', library_type:'users', library_id:'0', collection_key:'', roots:[], has_key:false },
  ] })
  vi.spyOn(toolsApi, 'collections').mockResolvedValue({ items:[{key:'CAT', name:'GNSS', parent:''}], total:1, total_known:false, start:0 })
  vi.spyOn(toolsApi, 'items').mockResolvedValue({ items:[], total:0, start:0, next_start:null })
  const parent = { key:'PARENT01', title:'PPP Study' } as ZoteroItem
  const item = { key:'ATTACH01', filename:'study.pdf', is_pdf:true, version:4 } as ZoteroItem
  vi.spyOn(toolsApi, 'collectionItems').mockResolvedValue({ items:[parent], total:1, start:0, server_id:'', next_cursor:null })
  vi.spyOn(toolsApi, 'attachments').mockResolvedValue({ item:parent, items:[item,{ ...item,key:'ATTACH02',filename:'supplement.pdf' }], total:2, start:0, server_id:'', next_start:null })
  vi.spyOn(knowledgeApi, 'startCreation').mockResolvedValue(empty)
  const stage = vi.spyOn(toolsApi, 'stageAttachment').mockImplementation(async (_session, request_id) => ({ ...empty, items:[{ id:'i',filename:'study.pdf',request_id,status:'ready' }] }))
  const created = vi.fn()
  vi.spyOn(knowledgeApi, 'commitCreation').mockResolvedValue({ base,items:[] })
  render(<LibraryCreate visibility="private" onCancel={() => {}} onCreated={created} />)
  fireEvent.change(screen.getByLabelText('文献库名称'),{ target:{value:'Zotero 阅读'} })
  fireEvent.click(screen.getByRole('radio',{ name:'本地 Zotero' }))
  expect(await screen.findByRole('button',{ name:'更多分类' })).toBeVisible()
  fireEvent.change(screen.getByLabelText('分类'), { target: { value: 'CAT' } })
  expect(await screen.findByText('PPP Study')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '查看附件' }))
  fireEvent.click(await screen.findByRole('button',{ name:'选择 study.pdf' }))
  expect(stage).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button',{ name:'创建文献库' }))
  await waitFor(() => expect(created).toHaveBeenCalledOnce())
  expect(stage).toHaveBeenCalledExactlyOnceWith('session',expect.any(String),{ connection:'bridge', attachment_key:'ATTACH01', expected_version:4, expected_server_id:'' },expect.any(AbortSignal))
})
it('searches all Zotero books and batches PDF selection after journal and year filtering', async () => {
  vi.spyOn(toolsApi, 'connections').mockResolvedValue({ can_manage_local: false, items: [
    { id:'conn', name:'Zotero', backend:'connector', enabled:true, status:'connected', library_type:'users', library_id:'0', collection_key:'', roots:[], has_key:false },
  ] })
  vi.spyOn(toolsApi, 'collections').mockResolvedValue({ items:[], total:0, total_known:true, start:0 })
  const journal = (key: string, title: string, publication_title: string, date: string, doi = '') =>
    ({ key, title, publication_title, date, doi, item_type:'journalArticle' } as ZoteroItem)
  const pdf = (key: string, parent_key: string, filename: string) =>
    ({ key, parent_key, filename, item_type:'attachment', is_pdf:true, version:3 } as ZoteroItem)
  const rows = [
    journal('PARENT01', 'PPP-B2b study', 'GPS Solutions', '07/2025', '10.1007/test'),
    journal('PARENT02', 'Duplicate entry', 'GPS SOLUTIONS', '2025-07-01', 'https://doi.org/10.1007/TEST'),
    pdf('ATTACH01', 'PARENT01', 'study.pdf'),
    pdf('ATTACH02', 'PARENT02', 'second-copy.pdf'),
    journal('PARENT03', 'Galileo study', 'GPS SOLUTIONS', '2025'),
    pdf('ATTACH03', 'PARENT03', 'galileo.pdf'),
    journal('PARENT04', 'Older article', 'GPS Solutions', '2024'),
  ]
  const items = vi.spyOn(toolsApi, 'items').mockResolvedValue({
    items:rows, total:rows.length, start:0, total_known:true, next_start:null, server_id:'device',
  })
  const stage = vi.spyOn(toolsApi, 'stageAttachment')
  render(<LibraryCreate visibility="private" onCancel={() => {}} onCreated={() => {}} />)
  fireEvent.click(screen.getByRole('radio', { name:'本地 Zotero' }))
  expect(await screen.findByText('检索结果 · 3 条')).toBeVisible()
  expect(items).toHaveBeenCalledWith('conn', { q:'', tag:'', collection:'', start:0 }, expect.any(AbortSignal))
  expect(screen.queryByText('Duplicate entry')).toBeNull()
  fireEvent.change(screen.getByLabelText('期刊'), { target:{ value:'gps solutions' } })
  fireEvent.change(screen.getByLabelText('年份'), { target:{ value:'2025' } })
  expect(await screen.findByText('检索结果 · 2 条')).toBeVisible()
  fireEvent.click(screen.getByLabelText('second-copy.pdf'))
  fireEvent.click(screen.getByRole('button', { name:'勾选当前书目中的单个 PDF' }))
  fireEvent.click(screen.getByRole('button', { name:/添加已勾选的 PDF/ }))
  expect(await screen.findByText('已选 2 份 PDF')).toBeVisible()
  expect(stage).not.toHaveBeenCalled()
})

const ready: KnowledgeDocument = { id:'d', base_id:'base',filename:'论文.pdf',enabled:true,active_version_id:'v',status:'completed' }
function workspaceData(manages?: boolean) {
  vi.spyOn(knowledgeApi, 'listBases').mockResolvedValue({ items:[{ ...base,can_manage:manages }], can_create_shared:manages })
  vi.spyOn(knowledgeApi, 'listDocuments').mockResolvedValue({ items:[ready,{ ...ready,id:'f',filename:'失败.pdf',active_version_id:null,status:'failed' }] })
  vi.spyOn(knowledgeApi, 'listParsers').mockResolvedValue({ items:[] })
  vi.spyOn(knowledgeChatApi, 'models').mockResolvedValue({ items:[] })
  vi.spyOn(knowledgeChatApi, 'list').mockResolvedValue({ items:[] })
}

it('updates the display title from the filename context menu and retains the Zotero title', async () => {
  workspaceData()
  vi.mocked(knowledgeApi.listDocuments).mockResolvedValue({
    items: [{ ...ready, display_metadata: { title: 'Zotero 原始书目' } }],
  })
  const rename = vi.spyOn(knowledgeApi, 'renameDocument')
    .mockResolvedValue({ id: ready.id, custom_title: '我的 PPP 阅读笔记' })
  render(<KnowledgeWorkspace baseId="base" onLocationChange={() => {}} />)
  fireEvent.contextMenu(await screen.findByRole('button', { name: '论文.pdf' }))
  fireEvent.click(await screen.findByRole('menuitem', { name: '重命名' }))
  expect(screen.getByText('Zotero 原始书目')).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('GREAT 显示标题'), { target: { value: '我的 PPP 阅读笔记' } })
  fireEvent.click(screen.getByLabelText('保存名称'))
  expect(await screen.findByRole('button', { name: '我的 PPP 阅读笔记' })).toBeVisible()
  expect(rename).toHaveBeenCalledExactlyOnceWith(ready.id, '我的 PPP 阅读笔记')
})

it('lists accessible libraries separately from ordinary chat and adjusts the lower pane', async () => {
  workspaceData(true)
  vi.mocked(knowledgeApi.listBases).mockResolvedValue({
    items: [base, { ...base, id: 'personal', name: '我的 Zotero 库', visibility: 'private', source_type: 'zotero_snapshot' }],
    can_create_shared: true,
  })
  render(<KnowledgeWorkspace baseId="base" onLocationChange={() => {}} />)
  const picker = await screen.findByRole('combobox', { name: '当前知识库' })
  await waitFor(() => expect(screen.getByRole('button', { name: '新建文献库' })).toBeEnabled())
  fireEvent.mouseDown(picker)
  expect(await screen.findByRole('option', { name: /我的 Zotero 库/ })).toBeInTheDocument()
  expect(screen.getByRole('option', { name: /共享草稿/ })).toBeInTheDocument()
  expect(screen.queryByRole('option', { name: '普通对话' })).toBeNull()

  const splitter = screen.getByRole('separator', { name: '调整对话历史与文件库高度' })
  try {
    fireEvent.keyDown(splitter, { key: 'Home' })
    fireEvent.keyDown(splitter, { key: 'ArrowDown' })
    expect(splitter).toHaveAttribute('aria-valuenow', '18')
    expect(localStorage.getItem('great:knowledge:history-percent')).toBe('18')
  } finally {
    localStorage.removeItem('great:knowledge:history-percent')
  }
})


it('fails closed when the server omits management permission and unchecking a whole-library document makes the scope explicit', async () => {
  workspaceData()
  render(<KnowledgeWorkspace baseId="base" onLocationChange={() => {}} />)
  const checkbox = await screen.findByRole('checkbox',{ name:'选择 论文.pdf' })
  fireEvent.click(screen.getByRole('button',{ name:'全库' }))
  expect(checkbox).toBeChecked()
  fireEvent.click(checkbox)
  expect(screen.getByRole('button',{ name:'所选 0' })).toHaveAttribute('aria-pressed','true')
  expect(screen.getByLabelText('当前检索范围')).toHaveTextContent('普通对话')
  fireEvent.click(screen.getByRole('tab',{ name:'文档与解析' }))
  expect(screen.getByRole('button',{ name:'本地上传' })).toBeVisible()
  expect(screen.getByRole('button',{ name:'Zotero' })).toBeVisible()
  expect(screen.queryByRole('button',{ name:'MCP 工具' })).toBeNull()
  expect(screen.queryByLabelText('上传文献')).toBeNull()
  expect(screen.queryByRole('button',{ name:'停用 论文.pdf' })).toBeNull()
  expect(screen.queryByRole('button',{ name:'发布共享文献库' })).toBeNull()
})
it('requires explicit partial publication of a managed shared draft', async () => {
  workspaceData(true)
  const publish = vi.spyOn(knowledgeApi, 'publish').mockResolvedValue({ ...base,publication_status:'published' })
  render(<KnowledgeWorkspace baseId="base" onLocationChange={() => {}} />)
  await waitFor(() => expect(screen.getByRole('button', { name: '新建文献库' })).toBeEnabled())
  fireEvent.click(screen.getByRole('tab',{ name:'文档与解析' }))
  const button = await screen.findByRole('button',{ name:'发布共享文献库' })
  expect(button).toBeDisabled()
  fireEvent.click(await screen.findByRole('checkbox',{ name:'仅发布成功文献' }))
  fireEvent.click(button)
  await waitFor(() => expect(publish).toHaveBeenCalledWith('base', true))
  expect(screen.queryByRole('button',{ name:'发布共享文献库' })).toBeNull()
})

it('reopens a staged draft after remount and replays a lost commit with the original identity', async () => {
  const requestId = crypto.randomUUID(), commitId = crypto.randomUUID()
  sessionStorage.setItem('great:library-creation:workspace:private', JSON.stringify({ id:'persisted', commit:commitId }))
  vi.spyOn(knowledgeApi, 'creation').mockResolvedValue({ ...empty, id:'persisted', name:'断线后的草稿', source_type:'local_files', visibility:'private', items:[{ id:'item',filename:'done.pdf',request_id:requestId,status:'ready' }] })
  const stage = vi.spyOn(knowledgeApi, 'stageFile'), start = vi.spyOn(knowledgeApi, 'startCreation')
  const commit = vi.spyOn(knowledgeApi, 'commitCreation').mockResolvedValue({ base,items:[] })
  const finished = vi.fn()
  render(<LibraryCreate visibility="private" onCancel={() => {}} onCreated={finished} />)
  await screen.findByText('done.pdf')
  expect(screen.getByLabelText('文献库名称')).toHaveValue('断线后的草稿')
  fireEvent.click(screen.getByRole('button',{ name:'创建文献库' }))
  await waitFor(() => expect(finished).toHaveBeenCalledWith(base))
  expect(commit).toHaveBeenCalledWith('persisted',commitId)
  expect(start).not.toHaveBeenCalled()
  expect(stage).not.toHaveBeenCalled()
})

it('aborts an in-flight receive and cancels its durable session before returning', async () => {
  const cancelled = vi.fn(), commit = vi.spyOn(knowledgeApi, 'commitCreation')
  vi.spyOn(knowledgeApi, 'startCreation').mockResolvedValue(empty)
  vi.spyOn(knowledgeApi, 'creation').mockResolvedValue(empty)
  const remove = vi.spyOn(knowledgeApi, 'cancelCreation').mockResolvedValue({ ...empty,status:'cancelled' })
  const stage = vi.spyOn(knowledgeApi, 'stageFile').mockImplementation((_session, _id, _file, signal) => new Promise((_resolve,reject) =>
    signal!.addEventListener('abort', () => reject(new Error('接收已取消')), { once:true })))
  render(<LibraryCreate visibility="private" onCancel={cancelled} onCreated={() => {}} />)
  fireEvent.change(screen.getByLabelText('文献库名称'), { target:{value:'临时选择'} })
  chooseFiles(['large.pdf'])
  fireEvent.click(screen.getByRole('button',{ name:'创建文献库' }))
  await waitFor(() => expect(stage).toHaveBeenCalledOnce())
  fireEvent.click(screen.getByRole('button',{ name:'取消' }))
  await waitFor(() => expect(cancelled).toHaveBeenCalledOnce())
  expect(remove).toHaveBeenCalledWith('session')
  expect(commit).not.toHaveBeenCalled()
})

it('can replace a missing file in a recovered draft before creating with the full batch', async () => {
  sessionStorage.setItem('great:library-creation:workspace:private', JSON.stringify({ id:empty.id, commit:crypto.randomUUID(), entries:[{id:'first',name:'accepted.pdf'},{id:'second',name:'interrupted.pdf'}] }))
  vi.spyOn(knowledgeApi, 'creation').mockResolvedValue({ ...empty, name:'资料', visibility:'private', source_type:'local_files',
    items:[{ id:'accepted',filename:'accepted.pdf',request_id:'first',status:'ready' }] })
  const created = vi.fn(), commit = vi.spyOn(knowledgeApi, 'commitCreation').mockResolvedValue({ base,items:[] })
  const stage = vi.spyOn(knowledgeApi, 'stageFile').mockResolvedValue({ ...empty,items:[{id:'recovered',filename:'interrupted.pdf',request_id:'second',status:'ready'}] })
  render(<LibraryCreate visibility="private" onCancel={() => {}} onCreated={created} />)
  expect(await screen.findByText('interrupted.pdf')).toBeVisible()
  expect(screen.getByRole('button', { name: '仅用 1 份创建文献库' })).toBeEnabled()
  expect(commit).not.toHaveBeenCalled()
  const replacement = new File(['%PDF'], 'interrupted.pdf')
  fireEvent.change(screen.getByLabelText('重新选择 interrupted.pdf'),{target:{files:[replacement]}})
  fireEvent.click(screen.getByRole('button',{name:'重试 interrupted.pdf'}))
  await clickReadyCreate()
  await waitFor(() => expect(created).toHaveBeenCalledWith(base))
  expect(stage).toHaveBeenCalledWith(empty.id,'second',replacement,expect.any(AbortSignal))
})
