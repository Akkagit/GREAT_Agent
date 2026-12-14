/// <reference types="node" />
import { ReadableStream as NodeReadableStream } from 'node:stream/web'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { GlobalConversation } from '../components/GlobalConversation'
import { ExperimentWorkspace } from '../pages/ExperimentWorkspace'
import { KnowledgeWorkspace } from '../pages/KnowledgeWorkspace'
import { ResearchWorkspace } from '../pages/ResearchWorkspace'
import type { ResearchRun, ResearchSession } from '../api/research'
import { executionPreview } from './executionFixture'
import { legacyMonitorSnapshot } from './monitorFixture'

vi.mock('../api/skills', async original => {
  const module = await original<typeof import('../api/skills')>()
  return { ...module, skillsApi: { ...module.skillsApi, selection: async () => ({ skill_ids: [] }) } }
})

const apiMock = vi.hoisted(() => ({
  conversationModels: vi.fn(), listConversations: vi.fn(), ensureConversation: vi.fn(), getConversation: vi.fn(), sendConversationMessage: vi.fn(),
  getExperiment: vi.fn(), listProposals: vi.fn(), listTasks: vi.fn(),
  getExperimentMonitor: vi.fn(), openExperimentEvents: vi.fn(),
}))
vi.mock('../api/client', async original => {
  const value = await original<typeof import('../api/client')>()
  return { ...value, api: { ...value.api, ...apiMock } }
})

const ReadableStream = NodeReadableStream as unknown as typeof globalThis.ReadableStream
const encoder = new TextEncoder()
function json(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } })
}
function deferred<T>() {
  let resolve!: (value: T) => void
  return { promise: new Promise<T>(done => { resolve = done }), resolve: (value: T) => resolve(value) }
}
function connection() {
  let controller!: ReadableStreamDefaultController<Uint8Array>, closed = false
  const cancel = vi.fn(() => { closed = true })
  const body = new ReadableStream({ start(value) { controller = value }, cancel })
  return { response: new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }), cancel,
    push(id: number, payload: Record<string, unknown>, event = 'model_stream') {
      if (!closed) controller.enqueue(encoder.encode(`id: ${id}\nevent: ${event}\ndata: ${JSON.stringify(payload)}\n\n`))
    } }
}
let streams: Map<string, ReturnType<typeof connection>[]>
let handle: (path: string, method: string, init: RequestInit) => Response | Promise<Response>
beforeEach(() => {
  vi.resetAllMocks(); localStorage.clear(); sessionStorage.clear()
  streams = new Map()
  handle = path => { throw new Error(`Unexpected request ${path}`) }
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = new URL(String(input), 'http://localhost'), path = url.pathname + url.search
    if (url.pathname.endsWith('/events')) {
      const stream = connection()
      streams.set(path, [...streams.get(path) ?? [], stream])
      return Promise.resolve(stream.response)
    }
    return Promise.resolve(handle(path, init.method ?? 'GET', init))
  }))
  apiMock.conversationModels.mockResolvedValue({items:[{id:'default',name:'默认模型',configured:true}]})
    apiMock.listConversations.mockResolvedValue([])
    apiMock.ensureConversation.mockImplementation(async (id: string | null) => ({
    id: id ? 'experiment-chat' : 'global-chat', experiment_id: id, title: '对话', messages: [],
  }))
  apiMock.getExperiment.mockResolvedValue({ id: 'exp-1', status: 'draft', current_revision: 1,
    current_revision_id: 'revision-1', spec: executionPreview.spec })
  apiMock.listProposals.mockResolvedValue([])
  apiMock.listTasks.mockResolvedValue([])
  apiMock.getExperimentMonitor.mockImplementation(id => legacyMonitorSnapshot(id, apiMock.listTasks))
  apiMock.openExperimentEvents.mockReturnValue(() => {})
})
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

async function broadcast(path: string, id: number, payload: Record<string, unknown>, event = 'model_stream') {
  await waitFor(() => expect(streams.get(path)?.length).toBeGreaterThan(0))
  await act(async () => { for (const stream of streams.get(path)!) stream.push(id, payload, event) })
}
function turn(chatId: string, requestId: string, text: string) {
  return { conversation_id: chatId, run_id: 'run-1', request_id: requestId, status: 'completed', timings: {},
    user_message: { id: 'user-1', request_id: requestId, role: 'user', status: 'completed', blocks: [{ type: 'text', text: '解释流式回答' }] },
    assistant_message: { id: 'answer-1', request_id: requestId, role: 'assistant', status: 'completed', blocks: [{ type: 'text', text }] } }
}

it.each(['global', 'experiment'] as const)('%s shows actual SSE during the pending turn and replaces it with one committed answer', async surface => {
  const pending = deferred<ReturnType<typeof turn>>()
  apiMock.sendConversationMessage.mockReturnValue(pending.promise)
  render(surface === 'global' ? <GlobalConversation /> : <ExperimentWorkspace experimentId="exp-1" />)
  const input = await screen.findByRole('textbox', { name: /message/i })
  await waitFor(() => expect(input).toBeEnabled())
  fireEvent.change(input, { target: { value: '解释流式回答' } })
  fireEvent.click(screen.getByRole('button', { name: '发送' }))
  await waitFor(() => expect(apiMock.sendConversationMessage).toHaveBeenCalledTimes(1))
  const [chatId, , requestId] = apiMock.sendConversationMessage.mock.calls[0] as [string, string, string]
  const path = `/api/v1/conversations/${chatId}/events`
  const identity = { request_id: requestId, run_id: 'run-1', call_id: 'call-1', format: 'text' }
  await broadcast(path, 1, { ...identity, content: '逐步', reasoning: '正在核对输入' })
  expect(await screen.findByText('逐步')).toBeInTheDocument()
  expect(screen.getByText('正在核对输入')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '取消回复' })).toBeInTheDocument()
  await broadcast(path, 2, { ...identity, content: '回答', reasoning: '' })
  expect(screen.getByText('逐步回答')).toBeInTheDocument()
  await broadcast(path, 3, { request_id: requestId, run_id: 'run-1' }, 'completed')
  await act(async () => pending.resolve(turn(chatId, requestId, '逐步回答')))
  await waitFor(() => expect(screen.queryByRole('button', { name: '取消回复' })).not.toBeInTheDocument())
  expect(screen.getAllByText('逐步回答')).toHaveLength(1)
  expect(screen.getAllByText('解释流式回答')).toHaveLength(1)
})

it('knowledge creates a fresh chat, streams a JSON answer while POST waits, then shows the validated answer once', async () => {
  const binding = { base_id: 'base-a', scope_mode: 'selected', document_ids: ['doc-a'], model_profile_id: 'default', binding_revision: 1 }
  const chat = { id: 'knowledge-chat', title: '文献对话', binding, messages: [], active_run_id: null }
  const pending = deferred<Response>()
  let requestId = ''
  handle = (path, method, init) => {
    if (path === '/api/v1/knowledge/bases') return json({ items: [{ id: 'base-a', name: '文献库' }] })
    if (path === '/api/v1/knowledge/bases/base-a/documents') return json({ items: [{ id: 'doc-a', base_id: 'base-a', filename: 'paper.md', title: '流式论文', enabled: true, active_version_id: 'v1', status: 'completed' }] })
    if (path === '/api/v1/knowledge/model-profiles') return json({ items: [{ id: 'default', name: 'GLM', configured: true, location: 'cloud', provider: 'glm' }] })
    if (path.startsWith('/api/v1/knowledge/conversations?')) return json({ items: [] })
    if (path === '/api/v1/knowledge/conversations' && method === 'POST') return json(chat)
    if (path === '/api/v1/knowledge/conversations/knowledge-chat') return json(chat)
    if (path === '/api/v1/knowledge/conversations/knowledge-chat/messages') {
      requestId = JSON.parse(String(init.body)).request_id
      return pending.promise
    }
    throw new Error(`Unexpected ${method} ${path}`)
  }
  render(<KnowledgeWorkspace baseId="base-a" onLocationChange={vi.fn()} />)
  fireEvent.click(await screen.findByRole('checkbox', { name: '选择 流式论文' }))
  fireEvent.change(screen.getByRole('textbox', { name: '文献问题' }), { target: { value: '解释流式回答' } })
  fireEvent.click(screen.getByRole('button', { name: '发送' }))
  await waitFor(() => expect(requestId).not.toBe(''))
  const path = '/api/v1/knowledge/conversations/knowledge-chat/events'
  const identity = { request_id: requestId, run_id: 'run-1', call_id: 'call-1', format: 'json' }
  await broadcast(path, 1, { ...identity, content: '{"answer":"文献逐步', reasoning: '检查文献证据' })
  expect(await screen.findByText('文献逐步')).toBeInTheDocument()
  expect(screen.getByText('检查文献证据')).toBeInTheDocument()
  expect(screen.queryByText(/\{"answer"/)).not.toBeInTheDocument()
  await broadcast(path, 2, { ...identity, content: '回答","source_ids":[],"answerable":false}', reasoning: '' })
  expect(screen.getByText('文献逐步回答')).toBeInTheDocument()
  await act(async () => pending.resolve(json(turn('knowledge-chat', requestId, '文献逐步回答'))))
  await waitFor(() => expect(screen.getByLabelText('文献回答')).toHaveTextContent('文献逐步回答'))
  expect(screen.queryByText('回答生成中 · 最终结果待校验')).not.toBeInTheDocument()
  expect(screen.getAllByText('文献逐步回答')).toHaveLength(1)
  expect(screen.getAllByText('解释流式回答')).toHaveLength(1)
})

it('research streams the accepted running job and removes its draft after authoritative polling completes', async () => {
  let session: ResearchSession = { id: 'session-1', title: '流式课题', goal: '核对结论', version: 1,
    material_revision: 1, state_revision: 0, settings: { model_profile_id: 'default', mode: 'quick' },
    materials: [], material_summary: [], active_run_id: null, messages: [], items: [], reports: [] }
  let run: ResearchRun = { id: 'research-run', session_id: session.id, request_id: '', status: 'running',
    stage: 'analyzing', message: '', model_profile_id: 'default', mode: 'quick' }
  handle = (path, method, init) => {
    if (path === '/api/v1/research/catalog') return json({ experiments: [], sources: [], documents: [], profiles: [{ id: 'default', name: 'GLM', configured: true }] })
    if (path === '/api/v1/research/sessions') return json({ items: [session] })
    if (path === '/api/v1/research/sessions/session-1') return json(session)
    if (path === '/api/v1/research/sessions/session-1/reports') return json({ items: [] })
    if (path === '/api/v1/research/sessions/session-1/runs' && method === 'POST') {
      const input = JSON.parse(String(init.body))
      run = { ...run, request_id: input.request_id, message: input.message }
      session = { ...session, active_run_id: run.id, messages: [{ id: 'u1', run_id: run.id, role: 'user', text: input.message, status: 'completed', blocks: [], sequence: 1 }] }
      return json(run, 202)
    }
    if (path === '/api/v1/research/runs/research-run') return json(run)
    throw new Error(`Unexpected ${method} ${path}`)
  }
  render(<ResearchWorkspace sessionId="session-1" onLocationChange={vi.fn()} />)
  fireEvent.change(await screen.findByRole('textbox', { name: '科研问题' }), { target: { value: '解释流式回答' } })
  fireEvent.click(screen.getByRole('button', { name: '发送问题' }))
  await screen.findByRole('button', { name: '停止分析' })
  const path = '/api/v1/research/sessions/session-1/events'
  await broadcast(path, 1, { run_id: run.id, type: 'model_stream', payload: {
    run_id: run.id, request_id: run.request_id, call_id: 'call-1', format: 'json', content: '{"answer":"科研逐步回答', reasoning: '核对原始材料',
  } })
  expect(await screen.findByText('科研逐步回答')).toBeInTheDocument()
  expect(screen.getByText('核对原始材料')).toBeInTheDocument()
  expect(screen.queryByText(/\{"answer"/)).not.toBeInTheDocument()
  run = { ...run, status: 'completed', stage: 'completed', result: { answer: '科研逐步回答', answer_blocks: [], answer_status: 'answered' } }
  session = { ...session, active_run_id: null, runs: [run], messages: [...session.messages,
    { id: 'a1', run_id: run.id, role: 'assistant', status: 'completed', text: '科研逐步回答', blocks: [], sequence: 2 }] }
  await broadcast(path, 2, { run_id: run.id, type: 'completed', payload: { run_id: run.id } }, 'completed')
  await waitFor(() => expect(screen.queryByRole('button', { name: '停止分析' })).not.toBeInTheDocument(), { timeout: 4000 })
  expect(screen.getAllByText('科研逐步回答')).toHaveLength(1)
  expect(screen.getAllByText('解释流式回答')).toHaveLength(1)
})
