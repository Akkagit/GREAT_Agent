/// <reference types="node" />
import { ReadableStream as NodeReadableStream } from 'node:stream/web'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { KnowledgeChat } from '../components/KnowledgeChat'
import { ResearchWorkspace } from '../pages/ResearchWorkspace'

vi.mock('../api/skills', async original => {
  const module = await original<typeof import('../api/skills')>()
  return { ...module, skillsApi: { ...module.skillsApi, selection: async () => ({ skill_ids: [] }) } }
})

const binding = { base_id: 'base-keyboard', scope_mode: 'selected' as const, document_ids: ['doc-keyboard'], model_profile_id: 'default', binding_revision: 1 }
const conversation = { id: 'chat-keyboard', title: '快捷键测试', binding, messages: [], active_run_id: null }
const session = { id: 'session-keyboard', title: '快捷键课题', goal: '', version: 1, material_revision: 1, state_revision: 0,
  settings: { model_profile_id: 'default', mode: 'quick' }, materials: [], material_summary: [], active_run_id: null, messages: [], items: [], reports: [] }
function json(value: unknown) { return new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } }) }

beforeEach(() => {
  sessionStorage.clear()
  localStorage.clear()
  // KnowledgeChat also has an in-memory fallback; explicitly start with a blank draft.
  sessionStorage.setItem('knowledge-draft:base-keyboard:chat-keyboard', '')
})
afterEach(() => vi.unstubAllGlobals())

async function renderComposer(surface: 'knowledge' | 'research') {
  const post = vi.fn()
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const path = new URL(String(input), 'http://localhost').pathname
    if (path.endsWith('/events')) return new Response(new NodeReadableStream() as unknown as ReadableStream, { headers: { 'Content-Type': 'text/event-stream' } })
    if (init.method === 'POST') {
      post(JSON.parse(String(init.body)))
      // Keep the real submission pending to exercise each form's in-flight guard.
      return new Promise<Response>(() => {})
    }
    if (path === '/api/v1/knowledge/conversations/chat-keyboard') return json(conversation)
    if (path === '/api/v1/research/catalog') return json({ experiments: [], sources: [], documents: [], profiles: [{ id: 'default', name: 'GLM', configured: true }] })
    if (path === '/api/v1/research/sessions') return json({ items: [session] })
    if (path === '/api/v1/research/sessions/session-keyboard') return json(session)
    if (path === '/api/v1/research/sessions/session-keyboard/reports') return json({ items: [] })
    throw new Error(`Unexpected request ${init.method ?? 'GET'} ${path}`)
  }))
  render(surface === 'knowledge'
    ? <KnowledgeChat baseId="base-keyboard" chatId="chat-keyboard" binding={binding}
        profiles={[{ id: 'default', name: 'GLM', configured: true, location: 'cloud', provider: 'glm' }]}
        onModelChange={vi.fn()} onRestoreBinding={vi.fn()} onCreated={vi.fn()} onSource={vi.fn()} />
    : <ResearchWorkspace sessionId="session-keyboard" onLocationChange={vi.fn()} />)
  const input = await screen.findByRole('textbox', { name: surface === 'knowledge' ? '文献问题' : '科研问题' })
  return { input: input as HTMLTextAreaElement, post }
}

it.each(['knowledge', 'research'] as const)('%s sends on Enter, inserts Alt+Enter in the draft, and keeps a pending follow-up unsent', async surface => {
  const user = userEvent.setup()
  const { input, post } = await renderComposer(surface)
  expect(input).not.toHaveAttribute('rows', '3')
  fireEvent.change(input, { target: { value: '第一行' } })
  await waitFor(() => expect(screen.getByRole('button', { name: surface === 'knowledge' ? '发送' : '发送问题' })).toBeEnabled())
  await user.click(input)
  await user.keyboard('{Alt>}{Enter}{/Alt}')
  await user.type(input, '第二行')
  expect(input).toHaveValue('第一行\n第二行')
  expect(post).not.toHaveBeenCalled()

  fireEvent.keyDown(input, { key: 'Enter', isComposing: true })
  expect(post).not.toHaveBeenCalled()
  await user.keyboard('{Enter}')
  await waitFor(() => expect(post).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ message: '第一行\n第二行' })))
  // Research retains the question until the server acknowledges acceptance.
  expect(input).toHaveValue(surface === 'knowledge' ? '' : '第一行\n第二行')

  await user.clear(input)
  expect(input).toHaveValue('')
  await user.type(input, '等待中的草稿')
  await user.keyboard('{Enter}')
  expect(post).toHaveBeenCalledTimes(1)
  expect(input).toHaveValue('等待中的草稿')
})

it('knowledge keeps its 2000-character limit when Alt+Enter inserts or replaces text', async () => {
  const user = userEvent.setup()
  const { input, post } = await renderComposer('knowledge')
  const fullDraft = '文'.repeat(2000)
  fireEvent.change(input, { target: { value: fullDraft } })
  await user.click(input)
  await user.keyboard('{Alt>}{Enter}{/Alt}')
  expect(input).toHaveValue(fullDraft)

  input.setSelectionRange(0, 1)
  await user.keyboard('{Alt>}{Enter}{/Alt}')
  expect(input).toHaveValue('\n' + '文'.repeat(1999))
  expect(post).not.toHaveBeenCalled()
})
