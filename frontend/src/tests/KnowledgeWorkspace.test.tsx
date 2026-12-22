import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { KnowledgeWorkspace } from '../pages/KnowledgeWorkspace'
import { renameTitle } from './renameTitle'

const document = { id: 'doc-a', base_id: 'base-a', filename: 'study.md', title: 'PPP 研究', enabled: true, active_version_id: 'version-a', status: 'completed' }
const binding = { base_id: 'base-a', scope_mode: 'selected', document_ids: ['doc-a'], model_profile_id: 'default', binding_revision: 1 }
const citation = { type: 'citation', source_id: 'S1', document_id: 'doc-a', version_id: 'version-a', chunk_id: 'chunk-a', title: 'PPP 研究', filename: 'study.md', evidence_text: '原始证据 3.4 min', source_sha256: 'hash', locations: [], quality_flags: [], available: true }
const emptyChat = { id: 'chat-a', title: '文献对话', binding, messages: [], active_run_id: null }
const answer = { id: 'answer-a', role: 'assistant', status: 'completed', blocks: [{ type: 'text', text: '依据文献为 **3.4 min** [S1]。' }, citation] }
let configured = true
let calls: { path: string; method: string; body: Record<string, unknown> }[]
let override: (path: string, method: string, init: RequestInit) => Response | Promise<Response> | undefined
function json(value: unknown, status = 200) { return new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } }) }
function deferred<T>() { let resolve!: (value: T) => void; return { promise: new Promise<T>(done => { resolve = done }), resolve: (value: T) => resolve(value) } }
beforeEach(() => {
  configured = true; calls = []; override = () => undefined
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = new URL(String(input), 'http://localhost'); const path = (url.pathname + url.search).replace('/api/v1/knowledge', ''); const method = init.method ?? 'GET'
    calls.push({ path, method, body: init.body && typeof init.body === 'string' ? JSON.parse(init.body) : {} })
    const result = override(path, method, init); if (result) return await result
    if (path.startsWith('/api/v1/skills/selection/')) return json({ skill_ids: [] })
    if (path === '/bases') return json({ items: [{ id: 'base-a', name: 'GNSS 文献' }, { id: 'base-b', name: '其他库' }] })
    if (path === '/bases/base-a/documents') return json({ items: [document] })
    if (path === '/bases/base-b/documents') return json({ items: [] })
    if (path === '/model-profiles') return json({ items: [{ id: 'default', name: 'GLM', configured, location: 'cloud', provider: 'glm' }] })
    if (path.startsWith('/conversations?')) return json({ items: [] })
    if (path === '/conversations' && method === 'POST') return json(emptyChat)
    if (path === '/conversations/chat-a' && method === 'GET') return json(emptyChat)
    if (path === '/conversations/chat-a/messages' && method === 'POST') return json({ conversation_id: 'chat-a', run_id: 'run-a', request_id: JSON.parse(String(init.body)).request_id, status: 'completed', user_message: { id: 'user-a', role: 'user', status: 'completed', blocks: [{ type: 'text', text: '问题' }] }, assistant_message: answer })
    if (path === '/conversations/chat-a/messages/answer-a/citations/S1') return json(citation)
    throw new Error(`Unexpected ${method} ${path}`)
  }))
})
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers() })

it('renames a literature conversation and its completed answer independently, including after reopening', async () => {
  let chatTitle: string | null = null
  let resultTitle: string | null = null
  override = (path, method, init) => {
    const chat = { ...emptyChat, custom_title: chatTitle, messages: [{ ...answer, custom_title: resultTitle }] }
    if (path === '/conversations/chat-a' && method === 'GET') return json(chat)
    if (path.startsWith('/conversations?')) return json({ items: [chat] })
    if (path === '/conversations/chat-a/title' && method === 'PATCH') {
      chatTitle = JSON.parse(String(init.body)).title
      return json({ id: 'chat-a', custom_title: chatTitle })
    }
    if (path === '/conversations/chat-a/messages/answer-a/title' && method === 'PATCH') {
      resultTitle = JSON.parse(String(init.body)).title
      return json({ id: 'answer-a', custom_title: resultTitle })
    }
  }
  const user = userEvent.setup()
  const open = () => render(<KnowledgeWorkspace baseId="base-a" chatId="chat-a" onLocationChange={vi.fn()} />)
  const view = open()
  await renameTitle(user, '重命名文献对话', '双频文献讨论')
  const history = within(screen.getByRole('navigation', { name: '历史文献对话' }))
  expect(await history.findByRole('button', { name: '双频文献讨论' })).toBeVisible()
  await renameTitle(user, '重命名文献成果', '文献对照结论')
  expect(await screen.findByRole('heading', { name: '文献对照结论' })).toBeVisible()
  view.unmount()
  open()
  expect(await screen.findByRole('heading', { name: '文献对照结论' })).toBeVisible()
  expect(screen.getByRole('heading', { name: '双频文献讨论' })).toBeVisible()
})

it('sends an unselected conversation and displays its private visibility', async () => {
  override = (path, method, init) => {
    if (path === '/conversations' && method === 'POST') return json({ ...emptyChat, visibility: 'private', binding: { ...binding, document_ids: [] } })
    if (path.endsWith('/messages') && method === 'POST') return json({ conversation_id: 'chat-a', run_id: 'run-a', request_id: JSON.parse(String(init.body)).request_id,
      status: 'completed', retrieval_mode: 'zotero_tools', retrieval_summary: { base_id: 'base-a', base_name: 'GNSS 文献', scope_mode: 'selected', document_count: 0, mode: 'zotero_tools', queries: [], hit_count: 0, evidence_count: 0 }, user_message: { id: 'u', role: 'user', status: 'completed', blocks: [{ type: 'text', text: '如何使用 Zotero？' }] }, assistant_message: { id: 'a', role: 'assistant', status: 'completed', blocks: [{ type: 'text', text: '可以直接查询已连接 Zotero。' }] } })
    return undefined
  }
  const user = userEvent.setup()
  render(<KnowledgeWorkspace baseId="base-a" onLocationChange={() => {}} />)
  await user.type(await screen.findByRole('textbox', { name: '文献问题' }), '如何使用 Zotero？')
  expect(screen.queryByText('请勾选至少一篇可检索文献。')).not.toBeInTheDocument()
  await waitFor(() => expect(screen.getByRole('button', { name: '发送' })).toBeEnabled())
  await user.click(screen.getByRole('button', { name: '发送' }))
  expect(await screen.findByText('可以直接查询已连接 Zotero。')).toBeInTheDocument()
  expect(screen.queryByText(/本轮检索/)).not.toBeInTheDocument()
  expect(calls.find(call => call.path === '/conversations' && call.method === 'POST')?.body).toMatchObject({ scope_mode: 'selected', document_ids: [] })
  expect(within(screen.getByRole('region', { name: '文献对话' })).getByText('仅自己可见')).toBeInTheDocument()
})

it('fills a Zotero directory query without sending it or selecting a document', async () => {
  configured = false
  const user = userEvent.setup()
  render(<KnowledgeWorkspace baseId="base-a" onLocationChange={() => {}} />)
  await user.click(await screen.findByRole('button', { name: 'Zotero 快捷查询' }))
  expect(screen.getByRole('textbox', { name: '文献问题' })).toHaveValue('查看已连接 Zotero 文献库的目录结构')
  expect(screen.getByRole('button', { name: '发送' })).toBeEnabled()
  expect(calls.some(call => call.path === '/conversations' && call.method === 'POST')).toBe(false)
})

it('sends the selected analysis depth from the compact composer and updates the automatic title', async () => {
  override = (path, method, init) => path === '/api/v1/skills' ? json({ items: [{ id: 'methods', name: '检查方法', description: '', source: 'zip', version: '1', installed: true, enabled: true }] }) : path.endsWith('/messages') && method === 'POST' ? json({
    conversation_id: 'chat-a', conversation_title: 'PPP收敛时间分析', run_id: 'run-a', request_id: JSON.parse(String(init.body)).request_id,
    status: 'completed', user_message: { id: 'u', role: 'user', status: 'completed', blocks: [{ type: 'text', text: '请分析收敛时间' }] }, assistant_message: answer,
  }) : undefined
  const user = userEvent.setup(), navigate = vi.fn()
  render(<KnowledgeWorkspace baseId="base-a" onLocationChange={navigate} />)
  await user.click(await screen.findByRole('checkbox', { name: '选择 PPP 研究' }))
  await user.click(screen.getByRole('button', { name: '分析深度' }))
  await user.click(await screen.findByRole('menuitem', { name: '深入' }))
  await user.click(screen.getByRole('button', { name: '选择技能' }))
  await user.click(await screen.findByRole('checkbox', { name: /检查方法/ }))
  await user.type(screen.getByRole('textbox', { name: '文献问题' }), '请分析收敛时间')
  await user.click(screen.getByRole('button', { name: '发送' }))
  expect(await screen.findByRole('heading', { name: 'PPP收敛时间分析' })).toBeInTheDocument()
  expect(within(screen.getByRole('navigation', { name: '历史文献对话' })).getByRole('button', { name: 'PPP收敛时间分析' })).toBeInTheDocument()
  expect(calls.find(call => call.path.endsWith('/messages'))?.body).toMatchObject({ analysis_depth: 'deep', skill_ids: ['methods'] })
  expect(calls.find(call => call.path.endsWith('/selection/knowledge/chat-a') && call.method === 'PUT')?.body).toEqual({ skill_ids: ['methods'] })
  expect(navigate).toHaveBeenCalledTimes(1)
})

it('starts a fresh editable draft from new conversation without creating a server record', async () => {
  const user = userEvent.setup()
  render(<KnowledgeWorkspace baseId="base-a" onLocationChange={() => {}} />)
  await user.type(await screen.findByRole('textbox', { name: '文献问题' }), '尚未发送的草稿')
  const chat = screen.getByRole('region', { name: '文献对话' })
  expect(screen.getAllByRole('button', { name: '新建对话' })).toHaveLength(1)
  await user.click(within(chat).getByRole('button', { name: '新建对话' }))
  expect(screen.getByRole('textbox', { name: '文献问题' })).toHaveValue('')
  expect(screen.getByRole('textbox', { name: '文献问题' })).toHaveFocus()
  expect(calls.some(call => call.path === '/conversations' && call.method === 'POST')).toBe(false)
})

it('selects a model from the composer menu and keeps its connection check available there', async () => {
  override = path => path === '/model-profiles' ? json({ items: [
    { id: 'default', name: 'GLM', configured: true, location: 'cloud', provider: 'glm' },
    { id: 'alternate', name: '另一模型', configured: true, location: 'cloud', provider: 'glm' },
  ] }) : path === '/model-profiles/alternate/test' ? json({ ok: true }) : undefined
  const user = userEvent.setup()
  render(<KnowledgeWorkspace baseId="base-a" onLocationChange={() => {}} />)
  await user.click(await screen.findByRole('checkbox', { name: '选择 PPP 研究' }))
  expect(screen.queryByRole('button', { name: '测试连接' })).toBeNull()
  await user.click(screen.getByRole('button', { name: '回答模型' }))
  await user.click(await screen.findByRole('menuitem', { name: '另一模型' }))
  expect(screen.getByRole('button', { name: '回答模型' })).toHaveTextContent('另一模型')
  await user.click(screen.getByRole('button', { name: '回答模型' }))
  await user.click(await screen.findByRole('menuitem', { name: '测试连接' }))
  expect(await screen.findByText('模型连接测试通过。')).toBeInTheDocument()
  fireEvent.change(screen.getByRole('textbox', { name: '文献问题' }), { target: { value: '模型切换后的问题' } })
  await user.click(screen.getByRole('button', { name: '发送' }))
  await waitFor(() => expect(calls.find(call => call.path === '/conversations' && call.method === 'POST')?.body.model_profile_id).toBe('alternate'))
})

it('uses explicitly selected documents for a bound turn and opens its persisted citation', async () => {
  const user = userEvent.setup(); const navigate = vi.fn()
  render(<KnowledgeWorkspace baseId="base-a" onLocationChange={navigate} />)
  await screen.findByRole('checkbox', { name: '选择 PPP 研究' })
  expect(screen.getByRole('button', { name: '发送' })).toBeDisabled()
  expect(screen.queryByText('请勾选至少一篇可检索文献。')).not.toBeInTheDocument()
  await user.click(screen.getByRole('checkbox', { name: '选择 PPP 研究' }))
  await user.type(screen.getByRole('textbox', { name: '文献问题' }), '收敛时间？')
  await user.click(screen.getByRole('button', { name: '发送' }))
  expect(await screen.findByText('3.4 min', { selector: 'strong' })).toBeInTheDocument()
  expect(calls.find(call => call.path === '/conversations' && call.method === 'POST')?.body).toMatchObject({ base_id: 'base-a', scope_mode: 'selected', document_ids: ['doc-a'] })
  expect(navigate).toHaveBeenCalledWith('base-a', 'chat-a')
  await user.click(screen.getByRole('button', { name: /S1.*PPP 研究/ }))
  const source = screen.getByRole('complementary', { name: '来源核对' })
  expect(await within(source).findByText('原始证据 3.4 min')).toBeInTheDocument()
  expect(within(source).getByText('版本 version-a')).toBeInTheDocument()
  expect(screen.queryByText(/问题和所选证据会发送至云端模型/)).not.toBeInTheDocument()
})

it('shows real active-version page and chunk counts in the library and parsing view', async () => {
  override = path => path === '/bases/base-a/documents' ? json({ items: [{ ...document, page_count: 16, chunk_count: 91 }] }) : undefined
  const user = userEvent.setup()
  render(<KnowledgeWorkspace baseId="base-a" onLocationChange={() => {}} />)
  const library = screen.getByRole('complementary', { name: '文献范围' })
  expect(await within(library).findByText(/16 页 · 91 个切片/)).toBeInTheDocument()
  await user.click(screen.getByRole('tab', { name: '文档与解析' }))
  expect(within(screen.getByRole('region', { name: '文献管理' })).getByText('16 页 · 91 个切片')).toBeInTheDocument()
})

it('restores immutable citations and reports unavailable sources without opening a newer original', async () => {
  override = (path) => path === '/conversations/chat-a' ? json({ ...emptyChat, messages: [answer] }) : path.endsWith('/citations/S1') ? json({ ...citation, available: false, reason: '文献已停用' }) : undefined
  const user = userEvent.setup()
  render(<KnowledgeWorkspace baseId="base-a" chatId="chat-a" onLocationChange={() => {}} />)
  await user.click(await screen.findByRole('button', { name: /S1.*PPP 研究/ }))
  const source = screen.getByRole('complementary', { name: '来源核对' })
  expect(await within(source).findByText('文献已停用')).toBeInTheDocument()
  expect(within(source).queryByRole('link', { name: /原文/ })).not.toBeInTheDocument()
})

it('lists each physical citation page once while retaining all evidence locations', async () => {
  const repeatedCitation = { ...citation, locations: [{ page_index: 1, page_label: '2', bbox: [10, 20, 50, 60] }, { page_index: 1, page_label: '2', bbox: [60, 20, 90, 60] }, { page_index: 2, page_label: '3', bbox: [10, 20, 50, 60] }] }
  override = path => path === '/conversations/chat-a' ? json({ ...emptyChat, messages: [{ ...answer, blocks: [answer.blocks[0], repeatedCitation] }] }) : undefined
  render(<KnowledgeWorkspace baseId="base-a" chatId="chat-a" onLocationChange={() => {}} />)
  const card = await screen.findByRole('button', { name: /S1.*PPP 研究/ })
  expect(card).toHaveTextContent('第 2 页、第 3 页')
  expect(card).not.toHaveTextContent('第 2 页、第 2 页')
})

it('keeps drafts across parsing tabs and library changes and ignores late chat details', async () => {
  const pending = deferred<Response>()
  override = path => path === '/conversations/chat-a' ? pending.promise : undefined
  const view = render(<KnowledgeWorkspace baseId="base-a" chatId="chat-a" onLocationChange={() => {}} />)
  const input = await screen.findByRole('textbox', { name: '文献问题' })
  fireEvent.change(input, { target: { value: '未发送草稿' } })
  fireEvent.click(screen.getByRole('tab', { name: '文档与解析' }))
  expect(getComputedStyle(input.closest('[role="tabpanel"]')!).display).toBe('none')
  expect(getComputedStyle(screen.getByRole('region', { name: '文献管理' }).closest('[role="tabpanel"]')!).display).not.toBe('none')
  fireEvent.click(screen.getByRole('tab', { name: '文献对话' }))
  expect(getComputedStyle(input.closest('[role="tabpanel"]')!).display).toBe('flex')
  expect(screen.getByRole('textbox', { name: '文献问题' })).toHaveValue('未发送草稿')
  view.rerender(<KnowledgeWorkspace baseId="base-b" onLocationChange={() => {}} />)
  await screen.findByText('此知识库还没有文献')
  await act(async () => pending.resolve(json({ ...emptyChat, messages: [answer] })))
  expect(screen.queryByText('3.4 min', { selector: 'strong' })).not.toBeInTheDocument()
  view.rerender(<KnowledgeWorkspace baseId="base-a" chatId="chat-a" onLocationChange={() => {}} />)
  expect(await screen.findByRole('textbox', { name: '文献问题' })).toHaveValue('未发送草稿')
})

it('cancels the owned request and keeps a failed retry idempotent', async () => {
  const pending = deferred<Response>(); let signal: AbortSignal | null = null
  override = (path, method, init) => {
    if (path.endsWith('/messages') && method === 'POST') { signal = init.signal ?? null; return pending.promise }
    if (path.endsWith('/cancel')) return json({ status: 'cancelled' })
  }
  const user = userEvent.setup()
  render(<KnowledgeWorkspace baseId="base-a" chatId="chat-a" onLocationChange={() => {}} />)
  await waitFor(() => expect(screen.getByRole('checkbox', { name: '选择 PPP 研究' })).toBeChecked())
  await user.type(screen.getByRole('textbox', { name: '文献问题' }), '问题')
  await user.click(screen.getByRole('button', { name: '发送' }))
  await user.click(await screen.findByRole('button', { name: '停止生成' }))
  await waitFor(() => expect(signal?.aborted).toBe(true))
  const turn = calls.find(call => call.path.endsWith('/messages'))!
  expect(calls.find(call => call.path.endsWith('/cancel'))?.body.request_id).toBe(turn.body.request_id)
  await act(async () => pending.resolve(json({ conversation_id: 'chat-a', assistant_message: answer })))
  expect(screen.queryByText('3.4 min', { selector: 'strong' })).not.toBeInTheDocument()
})

it('blocks unconfigured models with a concrete configuration hint', async () => {
  configured = false
  render(<KnowledgeWorkspace baseId="base-a" chatId="chat-a" onLocationChange={() => {}} />)
  expect(await screen.findByText(/请在服务器配置模型凭据/)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '发送' })).toBeDisabled()
})

it('reuses the same request identity after a failed send instead of generating a duplicate question', async () => {
  let attempts = 0
  override = (path, method) => path.endsWith('/messages') && method === 'POST' && ++attempts === 1 ? json({ error: { message: '连接中断，请重试' } }, 503) : undefined
  const user = userEvent.setup()
  render(<KnowledgeWorkspace baseId="base-a" chatId="chat-a" onLocationChange={() => {}} />)
  await waitFor(() => expect(screen.getByRole('checkbox', { name: '选择 PPP 研究' })).toBeChecked())
  const input = screen.getByRole('textbox', { name: '文献问题' })
  fireEvent.change(input, { target: { value: '重试的问题' } })
  await user.click(screen.getByRole('button', { name: '发送' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('连接中断，请重试')
  expect(input).toHaveValue('重试的问题')
  await user.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByText('3.4 min', { selector: 'strong' })
  const requests = calls.filter(call => call.path.endsWith('/messages'))
  expect(requests).toHaveLength(2)
  expect(requests[1].body.request_id).toBe(requests[0].body.request_id)
})

it('uses a fresh request identity when retrying a terminal 502 provider failure with the same question', async () => {
  let attempts = 0
  override = (path, method, init) => path === '/api/v1/skills' ? json({ items: [{ id: 'methods', name: '检查方法', description: '', source: 'zip', version: '1', installed: true, enabled: true }] }) : path.endsWith('/messages') && method === 'POST' && ++attempts === 1 ? json({ error: { code: 'model_proposal_error', category: 'provider', request_id: JSON.parse(String(init.body)).request_id, message: '模型本轮生成失败，请重试' } }, 502) : undefined
  const user = userEvent.setup()
  render(<KnowledgeWorkspace baseId="base-a" chatId="chat-a" onLocationChange={() => {}} />)
  await waitFor(() => expect(screen.getByRole('checkbox', { name: '选择 PPP 研究' })).toBeChecked())
  fireEvent.change(screen.getByRole('textbox', { name: '文献问题' }), { target: { value: '同一个问题' } })
  await user.click(screen.getByRole('button', { name: '发送' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('模型本轮生成失败，请重试')
  await user.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByText('3.4 min', { selector: 'strong' })
  const requests = calls.filter(call => call.path.endsWith('/messages'))
  expect(requests).toHaveLength(2)
  expect(requests[1].body.request_id).not.toBe(requests[0].body.request_id)
})

it.each(['gateway502', 'network'])('keeps the idempotency identity when the result is uncertain after %s', async failure => {
  let attempts = 0
  override = (path, method) => {
    if (path.endsWith('/messages') && method === 'POST' && ++attempts === 1) {
      if (failure === 'network') throw new TypeError('连接已中断')
      return json({ error: { message: '网关暂不可用' } }, 502)
    }
  }
  const user = userEvent.setup()
  render(<KnowledgeWorkspace baseId="base-a" chatId="chat-a" onLocationChange={() => {}} />)
  await waitFor(() => expect(screen.getByRole('checkbox', { name: '选择 PPP 研究' })).toBeChecked())
  fireEvent.change(screen.getByRole('textbox', { name: '文献问题' }), { target: { value: '结果未知的问题' } })
  await user.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByRole('alert')
  await user.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByText('3.4 min', { selector: 'strong' })
  const requests = calls.filter(call => call.path.endsWith('/messages'))
  expect(requests).toHaveLength(2)
  expect(requests[1].body.request_id).toBe(requests[0].body.request_id)
})

it('identifies semantic-index degradation when restoring a lexical-degraded turn', async () => {
  override = path => path === '/conversations/chat-a' ? json({ ...emptyChat, messages: [answer], retrieval_mode: 'lexical_degraded' }) : undefined
  render(<KnowledgeWorkspace baseId="base-a" chatId="chat-a" onLocationChange={() => {}} />)
  expect(await screen.findByText('语义索引暂不可用，本轮使用关键词检索')).toBeInTheDocument()
})

it('commits scope changes with the expected revision for the next turn and rechecks previously opened sources', async () => {
  override = (path, method, init) => {
    if (path === '/conversations/chat-a' && method === 'GET') return json({ ...emptyChat, messages: [answer] })
    if (path.endsWith('/binding') && method === 'PATCH') return json({ ...emptyChat, messages: [answer], binding: { ...binding, ...JSON.parse(String(init.body)), binding_revision: 2 } })
  }
  const user = userEvent.setup()
  render(<KnowledgeWorkspace baseId="base-a" chatId="chat-a" onLocationChange={() => {}} />)
  await user.click(await screen.findByRole('button', { name: /S1.*PPP 研究/ }))
  const source = screen.getByRole('complementary', { name: '来源核对' })
  await within(source).findByText('原始证据 3.4 min')
  await user.click(screen.getByRole('button', { name: '全库' }))
  fireEvent.change(screen.getByRole('textbox', { name: '文献问题' }), { target: { value: '使用更新后的范围' } })
  await user.click(screen.getByRole('button', { name: '发送' }))
  await waitFor(() => expect(calls.find(call => call.path.endsWith('/binding'))?.body).toEqual({ expected_revision: 1, scope_mode: 'all_enabled', document_ids: [], model_profile_id: 'default' }))
  await waitFor(() => expect(screen.queryByRole('complementary', { name: '来源核对' })).not.toBeInTheDocument())
})

it('aborts a pending turn when changing conversations and never applies its late completed answer', async () => {
  const pending = deferred<Response>(); let signal: AbortSignal | null = null; let sentRequestId = ''
  override = (path, method, init) => {
    if (path === '/conversations/chat-b') return json({ ...emptyChat, id: 'chat-b', title: '另一个对话' })
    if (path.endsWith('/messages') && method === 'POST') { signal = init.signal ?? null; sentRequestId = JSON.parse(String(init.body)).request_id; return pending.promise }
  }
  const user = userEvent.setup(); const view = render(<KnowledgeWorkspace baseId="base-a" chatId="chat-a" onLocationChange={() => {}} />)
  await waitFor(() => expect(screen.getByRole('checkbox', { name: '选择 PPP 研究' })).toBeChecked())
  fireEvent.change(screen.getByRole('textbox', { name: '文献问题' }), { target: { value: '正在等待的提问' } })
  await user.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByRole('button', { name: '停止生成' })
  view.rerender(<KnowledgeWorkspace baseId="base-a" chatId="chat-b" onLocationChange={() => {}} />)
  await waitFor(() => expect(signal?.aborted).toBe(true))
  await act(async () => pending.resolve(json({ conversation_id: 'chat-a', request_id: sentRequestId, status: 'completed', user_message: { id: 'old-user', role: 'user', status: 'completed', blocks: [] }, assistant_message: answer })))
  expect(screen.queryByText('3.4 min', { selector: 'strong' })).not.toBeInTheDocument()
  expect(screen.getByRole('textbox', { name: '文献问题' })).toHaveValue('')
})

it('starts private unbound model chat with no libraries and reads only unbound history', async () => {
  override = path => path === '/bases' ? json({ items:[], can_create_shared:false }) : undefined
  const user = userEvent.setup()
  render(<KnowledgeWorkspace onLocationChange={() => {}} />)
  fireEvent.change(await screen.findByRole('textbox', { name:'文献问题' }), { target:{value:'请介绍精密定位'} })
  await waitFor(() => expect(screen.getByRole('button', { name:'发送' })).toBeEnabled())
  await user.click(screen.getByRole('button', { name:'发送' }))
  await waitFor(() => expect(calls.find(call => call.path === '/conversations' && call.method === 'POST')?.body).toMatchObject({ base_id:null, document_ids:[],scope_mode:'selected' }))
  expect(calls.some(call => call.path === '/conversations?unbound=true')).toBe(true)
  expect(calls.some(call => call.path === '/bases' && call.method === 'POST')).toBe(false)
  expect(calls.find(c => c.path.endsWith('/messages'))?.body).not.toHaveProperty('web_search')
})

it('explicitly searches in a private general conversation and renders only safe source links', async () => {
  const chat = { ...emptyChat, binding: { ...binding, base_id: null, document_ids: [] } }
  const source = { type: 'web_citation', source_id: 'W1', url: 'https://igs.org/news', host: 'igs.org',
    title: 'IGS 公告', published_at: '2026-05-01', retrieved_at: '2026-05-04T00:00:00Z', snippet: '网页摘要测试' }
  override = (path, method, init) => {
    if (path === '/bases') return json({ items: [] })
    if (path === '/model-profiles') return json({ items: [{ id: 'default', name: 'GLM', configured: true, capabilities: ['web_search'] }] })
    if (path === '/conversations' && method === 'POST') return json(chat)
    if (path.endsWith('/messages')) return json({ conversation_id: chat.id, request_id: JSON.parse(String(init.body)).request_id,
      status: 'completed', assistant_message: { ...answer, blocks: [{ type: 'text', text: '网页回答[W1] [模型链接](https://bad.test) ![像素](https://bad.test/image)' }, source,
        { ...source, url: 'javascript:bad()', title: '伪造来源' }] } })
  }
  const user = userEvent.setup()
  render(<KnowledgeWorkspace onLocationChange={() => {}} />)
  const toggle = await screen.findByRole('button', { name:'联网搜索' })
  await waitFor(() => expect(toggle).toBeEnabled())
  expect(toggle).toHaveAttribute('aria-pressed', 'false')
  await user.click(toggle)
  fireEvent.change(screen.getByRole('textbox', { name:'文献问题' }), { target: { value: '最新 IGS 公告' } })
  await user.click(screen.getByRole('button', { name:'发送' }))
  const link = await screen.findByRole('link', { name:/IGS 公告/ })
  expect(link).toHaveAttribute('href', source.url)
  expect(link).toHaveAttribute('rel', 'noopener noreferrer')
  expect(screen.queryByRole('link', { name:'模型链接' })).not.toBeInTheDocument()
  expect(screen.queryByRole('img', { name:'像素' })).not.toBeInTheDocument()
  expect(screen.queryByText(/伪造来源/)).not.toBeInTheDocument()
  expect(calls.find(c => c.path.endsWith('/messages'))?.body).toMatchObject({ web_search: true })
  expect(calls.find(c => c.path.endsWith('/messages'))?.body).not.toHaveProperty('academic_search')
})

it('combines selected documents with independent web and OpenAlex sources in a private chat', async () => {
  const paper = { type:'academic_citation', source_id:'A1', url:'https://doi.org/10.1000/example', host:'doi.org',
    title:'PPP convergence', authors:'J. Test', venue:'Journal', doi:'10.1000/example',
    published_at:'2025', retrieved_at:'2026-05-04T00:00:00Z', snippet:'Test abstract' }
  override = (path, _method, init) => {
    if (path === '/model-profiles') return json({ items:[{ id:'default', name:'GLM', configured:true, capabilities:['web_search','academic_search','joint_search'] }] })
    if (path.endsWith('/messages')) return json({ conversation_id:'chat-a', request_id:JSON.parse(String(init.body)).request_id,
      status:'completed', assistant_message:{ ...answer, blocks:[
        {type:'text',text:'结论[S1][A1] [伪链接](https://bad.test)',search_info:{queries:{academic:'precise point positioning'},notices:['网页超时']}},
        citation, paper, {...paper, source_id:'A2',title:'伪造论文',url:'https://bad.test/',host:'bad.test'} ] } })
  }
  const user=userEvent.setup()
  render(<KnowledgeWorkspace baseId="base-a" chatId="chat-a" onLocationChange={vi.fn()} />)
  const web=await screen.findByRole('button',{name:'联网搜索'})
  const academic=screen.getByRole('button',{name:'学术搜索'})
  await waitFor(()=>expect(academic).toBeEnabled())
  expect(academic).toHaveAttribute('aria-pressed','false')
  await user.click(academic)
  expect(web).toHaveAttribute('aria-pressed','false')
  await user.click(web)
  fireEvent.change(screen.getByRole('textbox',{ name:'文献问题' }), {target:{value:'比较 PPP'}})
  await user.click(screen.getByRole('button',{name:'发送'}))
  expect(await screen.findByRole('link',{name:/PPP convergence/})).toHaveAttribute('href',paper.url)
  expect(screen.getByText(/查看原文证据/)).toBeInTheDocument()
  expect(screen.getByText('网页超时')).toBeInTheDocument()
  expect(screen.queryByText(/伪造论文/)).not.toBeInTheDocument()
  expect(screen.queryByRole('link',{name:'伪链接'})).not.toBeInTheDocument()
  expect(calls.find(c => c.path.endsWith('/messages'))?.body).toMatchObject({web_search:true,academic_search:true})
})

it('preserves the historic selection through roster failure and waits for confirmation when the retried roster omits it', async () => {
  let retry = false
  override = path => {
    if (path === '/bases/base-a/documents') return retry ? json({items:[]}) : json({detail:'读取失败'},503)
  }
  const user = userEvent.setup()
  render(<KnowledgeWorkspace baseId="base-a" chatId="chat-a" onLocationChange={() => {}} />)
  await user.type(await screen.findByRole('textbox',{ name:'文献问题' }), '继续回答')
  expect(screen.getByRole('button',{ name:'发送' })).toBeDisabled()
  retry = true
  await user.click(screen.getByRole('button',{ name:'重新读取文献' }))
  expect(await screen.findByText('所选文献中有 1 篇目前不可用。')).toBeVisible()
  expect(screen.getByRole('button',{ name:'发送' })).toBeDisabled()
  expect(calls.some(call => call.path.endsWith('/binding'))).toBe(false)
  await user.click(screen.getByRole('button',{ name:'转为普通对话' }))
  await waitFor(() => expect(screen.getByRole('button',{name:'发送'})).toBeEnabled())
})
