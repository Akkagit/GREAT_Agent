/// <reference types="node" />
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { ReadableStream as NodeReadableStream } from 'node:stream/web'
import { MarkdownContent } from '../components/MarkdownContent'
import { KnowledgeChat } from '../components/KnowledgeChat'

vi.mock('../api/skills', async original => {
  const module = await original<typeof import('../api/skills')>()
  return { ...module, skillsApi: { ...module.skillsApi, selection: async () => ({ skill_ids: [] }) } }
})

// jsdom omits Web Streams. Node implements the browser interface, while its
// type declarations include additional BYOB overloads absent from lib.dom.
const ReadableStream = NodeReadableStream as unknown as typeof globalThis.ReadableStream

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers() })

it('renders inline and display mathematics with equation labels while preserving every code delimiter', () => {
  const source = String.raw`结论 $x_i^2$，兼容 \(a_1\)。

$$\frac{a}{b}\tag{12}$$

\[\begin{pmatrix}a&b\\c&d\end{pmatrix}\]

行内代码：\`\(literal\) $raw$\`

\`\`\`tex
\[literal\] $$raw$$
\`\`\``.replaceAll('\\`', '`')
  const page = render(<MarkdownContent>{source}</MarkdownContent>)
  expect(page.container.querySelectorAll('.katex')).toHaveLength(4)
  expect(page.container.querySelectorAll('.katex-display')).toHaveLength(2)
  expect(page.container.querySelector('.tag')).toHaveTextContent('(12)')
  expect(page.container.querySelector('p > code')).toHaveTextContent(String.raw`\(literal\) $raw$`)
  expect(page.container.querySelector('pre > code')?.textContent).toBe(String.raw`\[literal\] $$raw$$` + '\n')
})

it('falls back only at a malformed formula and refuses trusted HTML commands', () => {
  const page = render(<MarkdownContent>{String.raw`正常 **结论** $x^2$；坏公式 $\badcommand{x}$ 后文保留。

$\href{javascript:alert(1)}{danger}$

<script>window.bad=true</script>`}</MarkdownContent>)
  expect(page.container.querySelector('.katex')).toBeInTheDocument()
  expect(screen.getByText('结论', { selector: 'strong' })).toBeInTheDocument()
  expect(page.container).toHaveTextContent('后文保留。')
  expect(page.container.querySelector('a[href^="javascript:"], script')).toBeNull()
  expect(page.container).toHaveTextContent('\\badcommand')
})

it('preserves unclosed and nested-marker code fences without interpreting math delimiters', () => {
  const text = '```tex\n~~~\n\\[literal\\]\n\\(also literal\\)'
  const page = render(<MarkdownContent>{text}</MarkdownContent>)
  expect(page.container.querySelector('pre > code')?.textContent).toBe('~~~\n\\[literal\\]\n\\(also literal\\)\n')
  expect(page.container.querySelector('.katex')).toBeNull()
})

it('preserves a valid single-backtick code span containing a longer backtick run and TeX delimiters', () => {
  const page = render(<MarkdownContent>{'`before ``` \\(x_i\\) after`'}</MarkdownContent>)
  expect(page.container.querySelector('p > code')?.textContent).toBe('before ``` \\(x_i\\) after')
  expect(page.container.querySelector('.katex')).toBeNull()
})

const binding = { base_id: 'base-a', scope_mode: 'selected' as const, document_ids: ['doc-a'], model_profile_id: 'default', binding_revision: 1 }
const retrieval = { base_id: 'base-a', base_name: 'GNSS 文献', scope_mode: 'selected', document_count: 1, hit_count: 7, evidence_count: 3 }
const chat = { id: 'chat-a', title: '', binding, messages: [{ id: 'u', role: 'user', status: 'completed', blocks: [{ type: 'text', text: '短问题' }] }], active_run_id: null, stage: 'completed', retrieval_summary: retrieval }
const props = { baseId: 'base-a', chatId: 'chat-a', binding, profiles: [{ id: 'default', name: 'GLM', configured: true, location: 'cloud', provider: 'glm' }], onModelChange() {}, onRestoreBinding() {}, onCreated() {}, onSource() {} }
function json(value: unknown) { return new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } }) }

const formula = { latex: String.raw`N_{ij}=\frac{a_i-a_j}{\lambda}`, equation_number: '10', page_index: 3, bbox: [20, 40, 200, 90], source_sha256: 'a'.repeat(64), image_sha256: 'b'.repeat(64), model: 'local-review', status: 'locally_reviewed' }
const formulaCitation = { type: 'citation', source_id: 'S1', document_id: 'doc-a', version_id: 'version-a', chunk_id: 'chunk-a', title: 'Tao study', filename: 'tao.pdf', evidence_text: 'Authoritative literal evidence', source_sha256: 'a'.repeat(64), locations: [{ page_index: 3, page_label: '4' }], quality_flags: [], available: true }

it('continues a partial Zotero inventory without replacing the user draft or showing the old base title', async () => {
  const messages: string[] = []
  const topic = { purpose: 'inventory', scan_complete: true, exact_count: false, raw_records_seen: 25,
    unique_papers: 20, screened_papers: 12, direct_count: 3, related_count: 2, uncertain_count: 15,
    excluded_count: 0, unresolved_duplicate_groups: 0, can_resume: true, semantic: false, fulltext: false,
    scope_names: ['本机 Zotero'], warnings: [] }
  vi.stubGlobal('fetch', vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
    if (String(input).endsWith('/messages')) {
      const body = JSON.parse(String(init?.body)); messages.push(body.message)
      return json({ conversation_id: 'chat-a', request_id: body.request_id, run_id: 'new-run', status: 'completed',
        user_message: { id: 'new-user', role: 'user', status: 'completed', request_id: body.request_id, blocks: [{ type: 'text', text: body.message }] },
        assistant_message: { id: 'new-answer', role: 'assistant', status: 'completed', blocks: [{ type: 'text', text: '已继续核对摘要' }] },
        retrieval_summary: { ...retrieval, request_id: body.request_id, mode: 'zotero_research', zotero_research: { ...topic, can_resume: false } } })
    }
    if (String(input).endsWith('/events')) return new Response(new ReadableStream({ start() {} }), { headers: { 'Content-Type': 'text/event-stream' } })
    return json({ ...chat, retrieval_summary: { ...retrieval, run_id: 'old-run', base_name: 'Tao旧知识库', mode: 'zotero_research', zotero_research: topic } })
  }))
  render(<KnowledgeChat {...props} />)
  const resume = await screen.findByRole('button', { name: '继续文献检索' })
  fireEvent.change(screen.getByRole('textbox', { name: '文献问题' }), { target: { value: '我还没写完的下一个问题' } })
  fireEvent.click(resume)
  expect(await screen.findByText('已继续核对摘要')).toBeInTheDocument()
  expect(messages).toEqual(['继续文献检索'])
  expect(screen.getByRole('textbox', { name: '文献问题' })).toHaveValue('我还没写完的下一个问题')
  expect(screen.queryByText(/Tao旧知识库/)).not.toBeInTheDocument()
})

it('marks a plain explicitly labeled core conclusion lead without rewriting answer or citation text', async () => {
  const text = '核心结论：先验改正保证兼容。\n\n兼容关系说明：详见原文[S1]。'
  const citation = { ...formulaCitation, evidence_text: '核心结论：原文引用保持不变。' }
  const onSource = vi.fn()
  vi.stubGlobal('fetch', vi.fn(async () => json({ ...chat, messages: [{ id: 'a', role: 'assistant', status: 'completed', blocks: [{ type: 'text', text }, citation] }] })))
  const view = render(<KnowledgeChat {...props} onSource={onSource} />)
  const lead = await screen.findByText('核心结论：先验改正保证兼容。')
  expect(lead.matches('.kw-core-conclusion > p:first-child')).toBe(true)
  expect(view.container.querySelectorAll('.kw-core-conclusion')).toHaveLength(1)
  expect(lead.nextElementSibling).toHaveTextContent('兼容关系说明：详见原文[S1]。')
  fireEvent.click(screen.getByRole('button', { name: /查看原文证据/ }))
  expect(onSource).toHaveBeenCalledWith({ conversationId: 'chat-a', messageId: 'a', citation })
})

it.each(['普通首段。', '> 核心结论：引用。', '```text\n核心结论：代码。\n```', '    核心结论：缩进代码。', '**核心结论：**已有强调。', '## 核心结论\n\n已有标题。'])('preserves existing prose, quotes and Markdown structures: %s', async text => {
  vi.stubGlobal('fetch', vi.fn(async () => json({ ...chat, messages: [{ id: 'a', role: 'assistant', status: 'completed', blocks: [{ type: 'text', text }] }] })))
  const view = render(<KnowledgeChat {...props} />)
  await screen.findByRole('article', { name: '文献回答' })
  expect(view.container.querySelector('.kw-core-conclusion')).toBeNull()
  if (text.startsWith('>')) expect(view.container.querySelector('blockquote')).toBeInTheDocument()
  if (text.includes('代码')) expect(view.container.querySelector('pre > code')).toBeInTheDocument()
  if (text.startsWith('**')) expect(view.container.querySelector('strong')).toBeInTheDocument()
  if (text.startsWith('##')) expect(view.container.querySelector('h2')).toBeInTheDocument()
})

it('restores locally reviewed page formulas next to their citation and opens the unchanged original identity', async () => {
  const citation = { ...formulaCitation, locations: [{ page_index: 0, page_label: '1' }, ...formulaCitation.locations], formula_transcriptions: [formula] }
  const onSource = vi.fn()
  vi.stubGlobal('fetch', vi.fn(async () => json({ ...chat, messages: [{ id: 'a', role: 'assistant', status: 'completed', blocks: [{ type: 'text', text: '请结合原页核对。' }, citation] }] })))
  render(<KnowledgeChat {...props} onSource={onSource} />)
  const section = await screen.findByRole('region', { name: '原文公式 (10)' })
  expect(within(section).getByText('原文公式 (10) · 已本地核对')).toBeInTheDocument()
  expect(section.querySelector('.katex-display .katex')).toBeInTheDocument()
  fireEvent.click(within(section).getByRole('button', { name: /S1.*第 4 页.*原文/ }))
  expect(onSource).toHaveBeenCalledWith({ conversationId: 'chat-a', messageId: 'a', citation, pageIndex: 3 })
  expect(onSource.mock.calls[0][0].citation.evidence_text).toBe('Authoritative literal evidence')
  fireEvent.click(screen.getByRole('button', { name: /查看原文证据/ }))
  expect(onSource).toHaveBeenLastCalledWith({ conversationId: 'chat-a', messageId: 'a', citation })
})

it('labels local PDF extraction as needing review', async () => {
  const citation = { ...formulaCitation, formula_transcriptions: [{ ...formula, model: 'local_pdf_text_v1', status: 'machine_transcription' }] }
  vi.stubGlobal('fetch', vi.fn(async () => json({ ...chat, messages: [{ id: 'a', role: 'assistant', status: 'completed', blocks: [citation] }] })))
  render(<KnowledgeChat {...props} />)
  expect(await screen.findByText('原文公式 (10) · 本地提取，需核对原页')).toBeInTheDocument()
})

it('deduplicates page formulas across citations, warns for machine transcriptions and ignores invalid structures', async () => {
  const machine = { ...formula, equation_number: '(11)', status: 'machine_transcription' }
  const citations = [
    { ...formulaCitation, formula_transcriptions: [{ ...formula, status: 'machine_transcription' }, machine, { ...formula, equation_number: '99', latex: '' }, { ...formula, equation_number: '98', source_sha256: 'c'.repeat(64) }, { ...formula, equation_number: '97', bbox: [0, 0, 0, 0] }, { ...formula, equation_number: '95', status: 'unknown' }, { ...formula, equation_number: '94', image_sha256: '' }, { ...formula, equation_number: '93', page_index: -1 }, null] },
    { ...formulaCitation, source_id: 'S2', formula_transcriptions: [formula] },
    { ...formulaCitation, source_id: 'S3', available: false, formula_transcriptions: [{ ...formula, equation_number: '96' }] },
  ]
  vi.stubGlobal('fetch', vi.fn(async () => json({ ...chat, messages: [{ id: 'a', role: 'assistant', status: 'completed', blocks: citations }] })))
  render(<KnowledgeChat {...props} />)
  await screen.findByRole('region', { name: '原文公式 (10)' })
  expect(screen.getAllByRole('region', { name: /原文公式/ })).toHaveLength(2)
  expect(screen.getByText('原文公式 (10) · 已本地核对')).toBeInTheDocument()
  expect(screen.getByText('原文公式 (11) · 机器转录，需核对原页')).toBeInTheDocument()
  expect(screen.queryByText(/原文公式 \((?:99|98|97|96)\)/)).toBeNull()
})

it('restores real retrieval counts and presents a short question without a separate user heading', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => json(chat)))
  render(<KnowledgeChat {...props} />)
  const question = await screen.findByRole('article', { name: '你的问题' })
  expect(within(question).queryByRole('heading')).toBeNull()
  expect(question).toHaveTextContent('短问题')
  expect(await screen.findByText(/GNSS 文献.*所选 1 篇.*命中 7.*证据 3/)).toBeInTheDocument()
})

it('shows the submitted question immediately, hides the empty state, and lets the successful server message replace it once', async () => {
  let finish!: (value: Response) => void
  let requestId = ''
  const pending = new Promise<Response>(resolve => { finish = resolve })
  vi.stubGlobal('fetch', vi.fn(async (input: string, init: RequestInit = {}) => {
    if (input.endsWith('/events')) return new Response(new ReadableStream(), { headers: { 'Content-Type': 'text/event-stream' } })
    if (input.endsWith('/messages')) { requestId = JSON.parse(String(init.body)).request_id; return pending }
    return json({ ...chat, messages: [] })
  }))
  render(<KnowledgeChat {...props} />)
  await waitFor(() => expect(screen.getByRole('button', { name: '回答模型' })).toBeEnabled())
  const input = screen.getByRole('textbox', { name: '文献问题' })
  fireEvent.change(input, { target: { value: '立刻可见的问题' } })
  fireEvent.click(screen.getByRole('button', { name: '发送' }))
  const bubble = screen.getByRole('article', { name: '你的问题' })
  expect(bubble).toHaveTextContent('立刻可见的问题')
  expect(bubble).toHaveTextContent('等待回答')
  expect(screen.queryByText('从文献证据开始提问')).toBeNull()
  expect(input).toHaveValue('')
  fireEvent.change(input, { target: { value: '等待时写下一条草稿' } })
  await act(async () => finish(json({ conversation_id: 'chat-a', request_id: requestId, status: 'completed', user_message: { id: 'server-user', role: 'user', request_id: requestId, status: 'completed', blocks: [{ type: 'text', text: '立刻可见的问题' }] }, assistant_message: { id: 'a', role: 'assistant', status: 'completed', blocks: [{ type: 'text', text: '已收到' }] } })))
  expect(screen.getAllByRole('article', { name: '你的问题' })).toHaveLength(1)
  expect(screen.queryByText('等待回答')).toBeNull()
  expect(screen.getByText('已收到')).toBeInTheDocument()
  expect(input).toHaveValue('等待时写下一条草稿')
})

it('keeps the first pending question when a newly created conversation receives its routed chat id', async () => {
  const onCreated = vi.fn()
  vi.stubGlobal('fetch', vi.fn(async (input: string) => {
    if (input.endsWith('/events')) return new Response(new ReadableStream(), { headers: { 'Content-Type': 'text/event-stream' } })
    if (input.endsWith('/messages')) return new Promise<Response>(() => {})
    return json({ ...chat, messages: [] })
  }))
  const view = render(<KnowledgeChat {...props} chatId={undefined} onCreated={onCreated} />)
  fireEvent.change(screen.getByRole('textbox', { name: '文献问题' }), { target: { value: '首轮问题' } })
  fireEvent.click(screen.getByRole('button', { name: '发送' }))
  await waitFor(() => expect(onCreated).toHaveBeenCalledOnce())
  view.rerender(<KnowledgeChat {...props} onCreated={onCreated} />)
  expect(screen.getByRole('article', { name: '你的问题' })).toHaveTextContent('首轮问题')
  expect(screen.queryByText('从文献证据开始提问')).toBeNull()
})

it('keeps a failed question beside its turn error without adopting an older retrieval summary', async () => {
  let finish!: (value: Response) => void
  const pending = new Promise<Response>(resolve => { finish = resolve })
  vi.stubGlobal('fetch', vi.fn(async (input: string) => {
    if (input.endsWith('/events')) return new Response(new ReadableStream(), { headers: { 'Content-Type': 'text/event-stream' } })
    if (input.endsWith('/messages')) return pending
    return json({ ...chat, messages: [] })
  }))
  render(<KnowledgeChat {...props} />)
  await waitFor(() => expect(screen.getByRole('button', { name: '回答模型' })).toBeEnabled())
  const input = screen.getByRole('textbox', { name: '文献问题' })
  fireEvent.change(input, { target: { value: '失败后保留的问题' } })
  fireEvent.click(screen.getByRole('button', { name: '发送' }))
  expect(screen.getByRole('article', { name: '你的问题' })).toHaveTextContent('失败后保留的问题')
  await act(async () => finish(new Response(JSON.stringify({ error: { message: '暂时无法发送' } }), { status: 503, headers: { 'Content-Type': 'application/json' } })))
  expect(screen.getByRole('alert')).toHaveTextContent('暂时无法发送')
  expect(input).toHaveValue('失败后保留的问题')
  expect(screen.getByRole('article', { name: '你的问题' })).toHaveTextContent('失败后保留的问题')
  expect(screen.getByRole('alert')).toHaveTextContent('本轮回答未完成')
  expect(screen.queryByText('等待回答')).toBeNull()
  expect(screen.queryByText(/命中 7/)).toBeNull()
})

it('refreshes a failed request and displays its persisted messages without replacing the earlier answer', async () => {
  let requestId = ''
  const priorAnswer = { id: 'old-answer', request_id: 'old-request', role: 'assistant', status: 'completed', blocks: [{ type: 'text', text: '上一轮完整回答' }] }
  vi.stubGlobal('fetch', vi.fn(async (input: string, init: RequestInit = {}) => {
    if (input.endsWith('/events')) return new Response(new ReadableStream(), { headers: { 'Content-Type': 'text/event-stream' } })
    if (input.endsWith('/messages')) {
      requestId = JSON.parse(String(init.body)).request_id
      return new Response(JSON.stringify({ error: { code: 'model_proposal_error', category: 'answer_validation', request_id: requestId, message: '模型回答未通过格式或引用校验，请重试。' } }), { status: 502, headers: { 'Content-Type': 'application/json' } })
    }
    return json({ ...chat, stage: requestId ? 'failed' : 'completed', messages: [priorAnswer, ...(requestId ? [
      { id: 'saved-user', request_id: requestId, role: 'user', status: 'completed', blocks: [{ type: 'text', text: '有没有使用技能？' }] },
      { id: 'saved-failure', request_id: requestId, role: 'assistant', status: 'failed', blocks: [{ type: 'text', text: '本轮回答生成失败，已保存问题。' }] },
    ] : [])], retrieval_summary: { ...retrieval, request_id: requestId || 'old-request', hit_count: requestId ? 2 : 7 } })
  }))
  const view = render(<KnowledgeChat {...props} />)
  await screen.findByText('上一轮完整回答')
  const input = screen.getByRole('textbox', { name: '文献问题' })
  fireEvent.change(input, { target: { value: '有没有使用技能？' } })
  fireEvent.click(screen.getByRole('button', { name: '发送' }))
  expect(await screen.findByText('本轮回答生成失败，已保存问题。')).toBeInTheDocument()
  expect(screen.getByText('上一轮完整回答')).toBeInTheDocument()
  expect(screen.getAllByRole('article', { name: '你的问题' })).toHaveLength(1)
  expect(input).toHaveValue('有没有使用技能？')
  expect(within(view.container.querySelector('.kw-messages') as HTMLElement).getByRole('alert')).toHaveTextContent('本轮回答未完成：模型回答未通过格式或引用校验，请重试。')
  expect(screen.getByText(/命中 2/)).toBeInTheDocument()
  expect(screen.queryByText(/命中 7/)).toBeNull()
})

it('shows the persisted retrieval timeout once and resends the restored question with a new request ID', async () => {
  const question = '这篇论文有什么新发现？'
  const message = '文献检索超时，请稍后重试或切换深入模式。'
  const requestIds: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (input: string, init: RequestInit = {}) => {
    if (input.endsWith('/events')) return new Response(new ReadableStream(), { headers: { 'Content-Type': 'text/event-stream' } })
    if (input.endsWith('/messages')) {
      const { request_id } = JSON.parse(String(init.body))
      requestIds.push(request_id)
      if (requestIds.length === 1) return new Response(JSON.stringify({
        error: { code: 'model_proposal_error', category: 'retrieval_timeout', message, request_id },
      }), { status: 502, headers: { 'Content-Type': 'application/json' } })
      return json({ conversation_id: chat.id, request_id, status: 'completed',
        user_message: { id: 'retry-user', request_id, role: 'user', status: 'completed', blocks: [{ type: 'text', text: question }] },
        assistant_message: { id: 'retry-answer', request_id, role: 'assistant', status: 'completed', blocks: [{ type: 'text', text: '重新检索成功' }] },
        retrieval_summary: { ...retrieval, request_id } })
    }
    return json({ ...chat, messages: requestIds.length ? [
      { id: 'user', request_id: requestIds[0], role: 'user', status: 'completed', blocks: [{ type: 'text', text: question }] },
      { id: 'failure', request_id: requestIds[0], role: 'assistant', status: 'failed', blocks: [{ type: 'text', text: message }] },
    ] : [] })
  }))
  render(<KnowledgeChat {...props} />)
  await waitFor(() => expect(screen.getByRole('button', { name: '回答模型' })).toBeEnabled())
  const input = screen.getByRole('textbox', { name: '文献问题' })
  fireEvent.change(input, { target: { value: question } })
  fireEvent.click(screen.getByRole('button', { name: '发送' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(message)
  expect(screen.getAllByText(/文献检索超时/)).toHaveLength(1)
  expect(input).toHaveValue(question)
  fireEvent.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByText('重新检索成功')
  expect(new Set(requestIds).size).toBe(2)
  expect(screen.queryByRole('alert')).toBeNull()
})

it('keeps current retrieval events when terminal refresh returns a summary belonging to an older request', async () => {
  let requestId = ''
  const streams: ReadableStreamDefaultController<Uint8Array>[] = []
  vi.stubGlobal('fetch', vi.fn(async (input: string, init: RequestInit = {}) => {
    if (input.endsWith('/events')) return new Response(new ReadableStream({ start(controller) { streams.push(controller) } }), { headers: { 'Content-Type': 'text/event-stream' } })
    if (input.endsWith('/messages')) { requestId = JSON.parse(String(init.body)).request_id; return new Promise<Response>(() => {}) }
    return json({ ...chat, messages: [...chat.messages, ...(requestId ? [{ id: 'new-user', request_id: requestId, role: 'user', status: 'completed', blocks: [{ type: 'text', text: '当前轮问题' }] }] : [])], retrieval_summary: { ...retrieval, request_id: 'old-request' } })
  }))
  render(<KnowledgeChat {...props} />)
  await screen.findByText('短问题')
  fireEvent.change(screen.getByRole('textbox', { name: '文献问题' }), { target: { value: '当前轮问题' } })
  fireEvent.click(screen.getByRole('button', { name: '发送' }))
  await waitFor(() => expect(streams).toHaveLength(2))
  await act(async () => streams.forEach(stream => stream.enqueue(new TextEncoder().encode(`id: 2\nevent: failed\ndata: ${JSON.stringify({ request_id: requestId, retrieval: { ...retrieval, hit_count: 2, evidence_count: 1 } })}\n\n`))))
  expect(await screen.findByText(/命中 2.*证据 1/)).toBeInTheDocument()
  expect(screen.queryByText(/命中 7/)).toBeNull()
})

it('recovers the matching completed answer after an uncertain HTTP failure without showing a false failure', async () => {
  let requestId = ''
  vi.stubGlobal('fetch', vi.fn(async (input: string, init: RequestInit = {}) => {
    if (input.endsWith('/events')) return new Response(new ReadableStream(), { headers: { 'Content-Type': 'text/event-stream' } })
    if (input.endsWith('/messages')) { requestId = JSON.parse(String(init.body)).request_id; throw new TypeError('HTTP response lost') }
    return json({ ...chat, messages: requestId ? [
      { id: 'saved-user', request_id: requestId, role: 'user', status: 'completed', blocks: [{ type: 'text', text: '已完成的问题' }] },
      { id: 'saved-answer', request_id: requestId, role: 'assistant', status: 'completed', blocks: [{ type: 'text', text: '服务端已完成的回答' }] },
    ] : [], retrieval_summary: { ...retrieval, request_id: requestId || 'old-request' } })
  }))
  render(<KnowledgeChat {...props} />)
  await waitFor(() => expect(screen.getByRole('button', { name: '回答模型' })).toBeEnabled())
  const input = screen.getByRole('textbox', { name: '文献问题' })
  fireEvent.change(input, { target: { value: '已完成的问题' } })
  fireEvent.click(screen.getByRole('button', { name: '发送' }))
  expect(await screen.findByText('服务端已完成的回答')).toBeInTheDocument()
  expect(screen.queryByRole('alert')).toBeNull()
  expect(input).toHaveValue('')
  expect(screen.getAllByRole('article', { name: '你的问题' })).toHaveLength(1)
})

it('ignores a failed turn refresh that arrives after the next turn has completed', async () => {
  const requestIds: string[] = []
  const streams: ReadableStreamDefaultController<Uint8Array>[] = []
  let finishFirst!: (value: Response) => void, finishOldRefresh!: (value: Response) => void
  const first = new Promise<Response>(resolve => { finishFirst = resolve })
  const oldRefresh = new Promise<Response>(resolve => { finishOldRefresh = resolve })
  let refreshes = 0
  const failedDetail = () => ({ ...chat, stage: 'failed', messages: [{ id: 'failed-user', role: 'user', request_id: requestIds[0], status: 'completed', blocks: [{ type: 'text', text: '失败的第一轮' }] }], retrieval_summary: { ...retrieval, request_id: requestIds[0], hit_count: 2 } })
  vi.stubGlobal('fetch', vi.fn(async (input: string, init: RequestInit = {}) => {
    if (input.endsWith('/events')) return new Response(new ReadableStream({ start(controller) { streams.push(controller) } }), { headers: { 'Content-Type': 'text/event-stream' } })
    if (input.endsWith('/messages')) {
      const requestId = JSON.parse(String(init.body)).request_id
      requestIds.push(requestId)
      return requestIds.length === 1 ? first : json({ conversation_id: 'chat-a', request_id: requestId, status: 'completed', user_message: { id: 'next-user', role: 'user', request_id: requestId, status: 'completed', blocks: [{ type: 'text', text: '接下来的问题' }] }, assistant_message: { id: 'next-answer', role: 'assistant', request_id: requestId, status: 'completed', blocks: [{ type: 'text', text: '下一轮成功回答' }] }, retrieval_summary: { ...retrieval, request_id: requestId, hit_count: 6 } })
    }
    if (!requestIds.length) return json(chat)
    return ++refreshes === 1 ? oldRefresh : json(failedDetail())
  }))
  render(<KnowledgeChat {...props} />)
  await screen.findByText('短问题')
  const input = screen.getByRole('textbox', { name: '文献问题' })
  fireEvent.change(input, { target: { value: '失败的第一轮' } })
  fireEvent.click(screen.getByRole('button', { name: '发送' }))
  await waitFor(() => expect(streams).toHaveLength(2))
  await act(async () => streams.forEach(stream => stream.enqueue(new TextEncoder().encode(`id: 2\nevent: failed\ndata: ${JSON.stringify({ request_id: requestIds[0], retrieval: { ...retrieval, hit_count: 2 } })}\n\n`))))
  await act(async () => finishFirst(new Response(JSON.stringify({ error: { code: 'model_proposal_error', category: 'provider', request_id: requestIds[0], message: '第一轮失败' } }), { status: 502, headers: { 'Content-Type': 'application/json' } })))
  await screen.findByRole('alert')
  fireEvent.change(input, { target: { value: '接下来的问题' } })
  fireEvent.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByText('下一轮成功回答')
  await act(async () => finishOldRefresh(json(failedDetail())))
  expect(screen.getByText('下一轮成功回答')).toBeInTheDocument()
  expect(screen.getByText(/命中 6/)).toBeInTheDocument()
  expect(screen.queryByText(/命中 2/)).toBeNull()
})

it('omits zero retrieval counts for a skill status response', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => json({ ...chat, retrieval_mode: 'skill_status', retrieval_summary: { ...retrieval, mode: 'skill_status', hit_count: 0, evidence_count: 0 } })))
  render(<KnowledgeChat {...props} />)
  await screen.findByText('短问题')
  expect(screen.queryByText(/命中 0|证据 0/)).toBeNull()
})

it.each([true, false])('describes full document text coverage without zero retrieval counts (complete=%s)', async complete => {
  vi.stubGlobal('fetch', vi.fn(async () => json({ ...chat, retrieval_mode: 'full_document', retrieval_summary: { ...retrieval, mode: 'full_document', hit_count: 0, evidence_count: 0, document_coverage: { page_count: 16, document_count: 1, complete } } })))
  render(<KnowledgeChat {...props} />)
  expect(await screen.findByText(complete ? '全文阅读 · 1篇 · 已读取16页文本' : '全文阅读 · 1篇 · 已读取16页文本 · 存在文本缺口')).toBeInTheDocument()
  expect(screen.queryByText(/命中 0|证据 0/)).toBeNull()
})

it('clears the pending bubble on cancel and on conversation changes and ignores the old completed turn', async () => {
  let finish!: (value: Response) => void
  const pending = new Promise<Response>(resolve => { finish = resolve })
  vi.stubGlobal('fetch', vi.fn(async (input: string) => {
    if (input.endsWith('/events')) return new Response(new ReadableStream(), { headers: { 'Content-Type': 'text/event-stream' } })
    if (input.endsWith('/messages')) return pending
    if (input.endsWith('/cancel')) return json({ status: 'cancelled' })
    return json({ ...chat, id: input.endsWith('chat-b') ? 'chat-b' : 'chat-a', messages: [] })
  }))
  const view = render(<KnowledgeChat {...props} />)
  await waitFor(() => expect(screen.getByRole('button', { name: '回答模型' })).toBeEnabled())
  fireEvent.change(screen.getByRole('textbox', { name: '文献问题' }), { target: { value: '取消的问题' } })
  fireEvent.click(screen.getByRole('button', { name: '发送' }))
  expect(screen.getByRole('article', { name: '你的问题' })).toHaveTextContent('取消的问题')
  fireEvent.click(screen.getByRole('button', { name: '停止生成' }))
  await waitFor(() => expect(screen.queryByRole('article', { name: '你的问题' })).toBeNull())
  expect(screen.getByRole('textbox', { name: '文献问题' })).toHaveValue('取消的问题')
  fireEvent.click(screen.getByRole('button', { name: '发送' }))
  expect(screen.getByRole('article', { name: '你的问题' })).toBeInTheDocument()
  view.rerender(<KnowledgeChat {...props} chatId="chat-b" />)
  await waitFor(() => expect(screen.getByRole('button', { name: '回答模型' })).toBeEnabled())
  expect(screen.queryByRole('article', { name: '你的问题' })).toBeNull()
  expect(screen.getByRole('textbox', { name: '文献问题' })).toHaveValue('')
  await act(async () => finish(json({ status: 'completed', conversation_id: 'chat-a', request_id: 'old', user_message: { id: 'old-user', role: 'user', blocks: [{ type: 'text', text: '旧问题' }] }, assistant_message: null })))
  expect(screen.queryByText('旧问题')).toBeNull()
})

it('captures a fast real retrieval event, stops the stream on completion and ignores late data after switching chats', async () => {
  let stream: ReadableStreamDefaultController<Uint8Array> | undefined
  let aborted = false
  let requestId = ''
  let finish!: (value: Response) => void
  const pending = new Promise<Response>(resolve => { finish = resolve })
  vi.stubGlobal('fetch', vi.fn(async (input: string, init: RequestInit = {}) => {
    if (input.endsWith('/events')) {
      init.signal?.addEventListener('abort', () => { aborted = true })
      return new Response(new ReadableStream({ start(controller) { stream = controller } }), { headers: { 'Content-Type': 'text/event-stream' } })
    }
    if (input.endsWith('/messages')) { requestId = JSON.parse(String(init.body)).request_id; return pending }
    return json(chat)
  }))
  const view = render(<KnowledgeChat {...props} />)
  await screen.findByText('短问题')
  fireEvent.change(screen.getByRole('textbox', { name: '文献问题' }), { target: { value: '检索' } })
  fireEvent.click(screen.getByRole('button', { name: '发送' }))
  await waitFor(() => expect(stream).toBeDefined())
  await act(async () => stream!.enqueue(new TextEncoder().encode(`id: 1\nevent: retrieving\ndata: ${JSON.stringify({ request_id: requestId, retrieval: { ...retrieval, hit_count: 9 } })}\n\n`)))
  expect(await screen.findByText(/正在检索「GNSS 文献」.*所选 1 篇.*命中 9/)).toBeInTheDocument()
  view.rerender(<KnowledgeChat {...props} chatId="chat-b" />)
  await waitFor(() => expect(aborted).toBe(true))
  await act(async () => finish(json({ status: 'completed', conversation_id: 'chat-a', request_id: 'old', assistant_message: null })))
  expect(screen.queryByText(/命中 9/)).toBeNull()
})

it.each([
  { mode: 'zotero_tools' },
  { mode: 'lexical', action: 'zotero_collections' },
])('describes an active Zotero directory query without paper scope or model output: %j', async progress => {
  vi.stubGlobal('fetch', vi.fn(async (input: string) => {
    if (input.endsWith('/events')) return new Response(new ReadableStream(), { headers: { 'Content-Type': 'text/event-stream' } })
    return json({ ...chat, messages: [], active_run_id: 'directory-run', stage: 'retrieving',
      retrieval_summary: { ...retrieval, ...progress, base_name: 'Tao 文献阅读完善验收', document_count: 0, hit_count: 0, evidence_count: 0 } })
  }))
  const view = render(<KnowledgeChat {...props} baseName="Tao 文献阅读完善验收" />)
  await waitFor(() => expect(screen.getByRole('button', { name: '回答模型' })).toBeEnabled())
  expect(screen.getByRole('status')).toHaveTextContent('正在读取 Zotero 目录结构')
  expect(screen.queryByText(/Tao 文献阅读完善验收|所选 0 篇|命中 0 条|证据 0 条/)).toBeNull()
  expect(view.container.querySelector('.model-stream')).toBeNull()
})

it('uses neutral progress before the server identifies a new request', async () => {
  let submitted = false
  vi.stubGlobal('fetch', vi.fn(async (input: string) => {
    if (input.endsWith('/events')) return new Response(new ReadableStream(), { headers: { 'Content-Type': 'text/event-stream' } })
    if (input.endsWith('/messages')) { submitted = true; return new Promise<Response>(() => {}) }
    return json({ ...chat, messages: [], retrieval_summary: undefined })
  }))
  render(<KnowledgeChat {...props} baseName="Tao 文献阅读完善验收" />)
  await waitFor(() => expect(screen.getByRole('button', { name: '发送' })).toBeDisabled())
  fireEvent.change(screen.getByRole('textbox', { name: '文献问题' }), { target: { value: '查看已连接 Zotero 文献库的目录结构。' } })
  await waitFor(() => expect(screen.getByRole('button', { name: '发送' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '发送' }))
  await waitFor(() => expect(submitted).toBe(true))
  expect(screen.getByRole('status')).toHaveTextContent('正在处理请求')
  expect(screen.queryByText(/Tao 文献阅读完善验收|正在准备检索/)).toBeNull()
})

it('keeps the Zotero action when an older server polls a generic snapshot during the same turn', async () => {
  const streams: ReadableStreamDefaultController<Uint8Array>[] = []
  let details = 0
  const summary = { ...retrieval, request_id: 'directory-request', run_id: 'directory-run', mode: 'lexical', document_count: 0 }
  vi.stubGlobal('fetch', vi.fn(async (input: string) => {
    if (input.endsWith('/events')) return new Response(new ReadableStream({ start(controller) { streams.push(controller) } }), { headers: { 'Content-Type': 'text/event-stream' } })
    details++
    return json({ ...chat, active_run_id: 'directory-run', stage: 'retrieving', retrieval_summary: summary,
      messages: [{ ...chat.messages[0], request_id: 'directory-request' }] })
  }))
  render(<KnowledgeChat {...props} />)
  await waitFor(() => expect(streams).toHaveLength(2))
  await act(async () => streams.forEach(stream => stream.enqueue(new TextEncoder().encode(`id: 1\nevent: retrieving\ndata: ${JSON.stringify({ request_id: 'directory-request', run_id: 'directory-run', retrieval: { ...summary, action: 'zotero_collections' } })}\n\n`))))
  expect(screen.getByRole('status')).toHaveTextContent('正在读取 Zotero 目录结构')
  await waitFor(() => expect(details).toBeGreaterThan(1), { timeout: 3000 })
  expect(screen.getByRole('status')).toHaveTextContent('正在读取 Zotero 目录结构')
  expect(screen.queryByText(/GNSS 文献.*所选/)).toBeNull()
})

it('disconnects a restored active conversation at its terminal event and never reconnects', async () => {
  const streams: ReadableStreamDefaultController<Uint8Array>[] = []
  let aborted = 0
  let streamRequests = 0
  let details = 0
  let finish!: (value: Response) => void
  const finalDetail = new Promise<Response>(resolve => { finish = resolve })
  vi.stubGlobal('fetch', vi.fn(async (input: string, init: RequestInit = {}) => {
    if (input.endsWith('/events')) {
      streamRequests++
      init.signal?.addEventListener('abort', () => { aborted++ })
      return new Response(new ReadableStream({ start(controller) { streams.push(controller) } }), { headers: { 'Content-Type': 'text/event-stream' } })
    }
    if (++details === 1) return json({ ...chat, active_run_id: 'run-a', stage: 'retrieving' })
    return new Promise<Response>((resolve, reject) => {
      init.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true })
      void finalDetail.then(resolve)
    })
  }))
  render(<KnowledgeChat {...props} />)
  // Retrieval progress and model text have independent subscribers to the same log.
  await waitFor(() => expect(streams).toHaveLength(2))
  await act(async () => streams.forEach(stream => stream.enqueue(new TextEncoder().encode(`id: 2\nevent: completed\ndata: ${JSON.stringify({ run_id: 'run-a', retrieval })}\n\n`))))
  await waitFor(() => expect(aborted).toBe(streams.length))
  expect(screen.queryByRole('button', { name: '停止生成' })).toBeNull()
  const completedConnections = streamRequests
  await act(async () => finish(json({ ...chat, messages: [...chat.messages, { id: 'a', role: 'assistant', status: 'completed', blocks: [{ type: 'text', text: '完成后的回答' }] }] })))
  expect(await screen.findByText('完成后的回答')).toBeInTheDocument()
  vi.useFakeTimers()
  await act(async () => { await vi.advanceTimersByTimeAsync(10000) })
  expect(streamRequests).toBe(completedConnections)
})

it('resubscribes model text when an uncertain submission is retried with the same request ID', async () => {
  const streams: { controller: ReadableStreamDefaultController<Uint8Array>; closed: boolean }[] = []
  const requestIds: string[] = []
  let rejectFirst!: (error: Error) => void
  const first = new Promise<Response>((_resolve, reject) => { rejectFirst = reject })
  vi.stubGlobal('fetch', vi.fn(async (input: string, init: RequestInit = {}) => {
    if (input.endsWith('/events')) {
      const entry = { controller: undefined as unknown as ReadableStreamDefaultController<Uint8Array>, closed: false }
      streams.push(entry)
      return new Response(new ReadableStream({ start(controller) { entry.controller = controller }, cancel() { entry.closed = true } }), { headers: { 'Content-Type': 'text/event-stream' } })
    }
    if (input.endsWith('/messages')) {
      requestIds.push(JSON.parse(String(init.body)).request_id)
      return requestIds.length === 1 ? first : new Promise<Response>(() => {})
    }
    return json(chat)
  }))
  render(<KnowledgeChat {...props} />)
  const input = await screen.findByRole('textbox', { name: '文献问题' })
  await waitFor(() => expect(input).not.toBeDisabled())
  fireEvent.change(input, { target: { value: '恢复同一问题' } })
  await waitFor(() => expect(screen.getByRole('button', { name: '发送' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '发送' }))
  await waitFor(() => expect(streams).toHaveLength(2))
  vi.useFakeTimers()
  await act(async () => { rejectFirst(new TypeError('network uncertain')) })
  await act(async () => { await vi.advanceTimersByTimeAsync(6000) })
  expect(streams.every(stream => stream.closed)).toBe(true)
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '发送' })); await vi.advanceTimersByTimeAsync(0) })
  expect(requestIds).toEqual([requestIds[0], requestIds[0]])
  await act(async () => {
    for (const stream of streams.filter(stream => !stream.closed)) {
      stream.controller.enqueue(new TextEncoder().encode(`id: 3\nevent: model_stream\ndata: ${JSON.stringify({ request_id: requestIds[0], run_id: 'run-a', call_id: 'call-a', format: 'json', content: '{"answer":"恢复后的实时回答', reasoning: '继续核对材料' })}\n\n`))
    }
    await vi.advanceTimersByTimeAsync(0)
  })
  expect(screen.getByText('恢复后的实时回答')).toBeInTheDocument()
  expect(screen.getByText('继续核对材料')).toBeInTheDocument()
})
