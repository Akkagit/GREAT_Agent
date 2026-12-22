/// <reference types="node" />
import { ReadableStream as NodeReadableStream } from 'node:stream/web'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { ModelStream } from '../components/ModelStream'
import { answerPrefix } from '../components/modelStreamText'

const ReadableStream = NodeReadableStream as unknown as typeof globalThis.ReadableStream
const encoder = new TextEncoder()
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

function connection() {
  let controller!: ReadableStreamDefaultController<Uint8Array>
  const cancelled = vi.fn()
  const body = new ReadableStream({ start(value) { controller = value }, cancel: cancelled })
  return { response: new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }), cancelled,
    push(value: string) { controller.enqueue(encoder.encode(value)) },
    bytes(value: Uint8Array) { controller.enqueue(value) }, end() { controller.close() } }
}
function event(id: number, payload: Record<string, unknown>, kind = 'model_stream') {
  return `id: ${id}\nevent: ${kind}\ndata: ${JSON.stringify(payload)}\n\n`
}
function delta(content: string, reasoning = '', call_id = 'first') {
  return { request_id: 'request', run_id: 'run', call_id, format: 'text', content, reasoning }
}

it('renders reasoning and UTF-8 answer fragments before completion, then leaves only reasoning', async () => {
  const stream = connection(); vi.stubGlobal('fetch', vi.fn().mockResolvedValue(stream.response))
  const view = render(<ModelStream url="/events" requestId="request" active />)
  await act(async () => {
    const bytes = encoder.encode(event(1, delta('中文答', '先核对证据')))
    for (let i = 0; i < bytes.length; i += 3) stream.bytes(bytes.slice(i, i + 3))
  })
  expect(await screen.findByText('中文答')).toBeInTheDocument()
  expect(screen.getByText('先核对证据')).toBeInTheDocument()
  await act(async () => stream.push(event(2, delta('案')) + event(3, { request_id: 'request' }, 'completed')))
  expect(screen.getByText('中文答案')).toBeInTheDocument()
  await waitFor(() => expect(stream.cancelled).toHaveBeenCalled())
  view.rerender(<ModelStream url="/events" requestId="request" active={false} />)
  expect(screen.queryByText('中文答案')).not.toBeInTheDocument()
  expect(screen.getByText('先核对证据')).toBeInTheDocument()
})

it('clears a previous call draft on a tool-only call and projects only a top-level JSON answer', async () => {
  const stream = connection(); vi.stubGlobal('fetch', vi.fn().mockResolvedValue(stream.response))
  render(<ModelStream url="/events" runId="run" active />)
  await act(async () => stream.push(event(1, { run_id: 'run', payload: delta('正在查询') })))
  expect(await screen.findByText('正在查询')).toBeInTheDocument()
  await act(async () => stream.push(event(2, { run_id: 'run', payload: delta('', '', 'tool') })))
  expect(screen.queryByText('正在查询')).not.toBeInTheDocument()
  await act(async () => stream.push(event(3, { run_id: 'run', payload: { ...delta('{"source_ids":["S1"],"answer":"可信回答', '复核完成', 'last'), format: 'json' } })))
  expect(screen.getByText('可信回答')).toBeInTheDocument()
  expect(screen.queryByText(/source_ids/)).not.toBeInTheDocument()
})

it('reconnects from its cursor, ignores old turns and deduplicates replayed deltas', async () => {
  vi.useFakeTimers(); vi.spyOn(Math, 'random').mockReturnValue(.5)
  const first = connection(), second = connection()
  const fetchMock = vi.fn().mockResolvedValueOnce(first.response).mockResolvedValueOnce(second.response)
  vi.stubGlobal('fetch', fetchMock)
  render(<ModelStream url="/events" requestId="request" active />)
  await act(async () => { await vi.advanceTimersByTimeAsync(0); first.push(event(1, { request_id: 'old' }, 'completed') + event(2, delta('第一段'))); await vi.advanceTimersByTimeAsync(0) })
  expect(screen.getByText('第一段')).toBeInTheDocument()
  await act(async () => { first.end(); await vi.advanceTimersByTimeAsync(500) })
  expect(fetchMock.mock.calls[1][1].headers['Last-Event-ID']).toBe('2')
  await act(async () => { second.push(event(2, delta('第一段')) + event(3, delta('第二段'))); await vi.advanceTimersByTimeAsync(0) })
  expect(screen.getByText('第一段第二段')).toBeInTheDocument()
})

it('isolates identities immediately and clears private output on redaction', async () => {
  const first = connection(), second = connection()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(first.response).mockResolvedValueOnce(second.response))
  const view = render(<ModelStream url="/events" requestId="request" active />)
  await act(async () => first.push(event(1, delta('旧正文', '旧思考'))))
  expect(await screen.findByText('旧正文')).toBeInTheDocument()
  view.rerender(<ModelStream url="/events" requestId="new" active />)
  expect(screen.queryByText('旧正文')).not.toBeInTheDocument()
  expect(screen.queryByText('旧思考')).not.toBeInTheDocument()
  await act(async () => second.push(event(2, { ...delta('私有正文', '私有思考'), request_id: 'new' })))
  expect(screen.getByText('私有正文')).toBeInTheDocument()
  await act(async () => second.push(event(3, { request_id: 'new', redacted: true })))
  expect(screen.queryByText('私有正文')).not.toBeInTheDocument()
  expect(screen.queryByText('私有思考')).not.toBeInTheDocument()
  await waitFor(() => expect(second.cancelled).toHaveBeenCalled())
})

it('hides a failed draft before its parent refreshes', async () => {
  const stream = connection(); vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(stream.response))
  render(<ModelStream url="/events" requestId="request" active />)
  await act(async () => stream.push(event(1, delta('未校验答案')) + event(2, { request_id: 'request' }, 'failed')))
  expect(screen.queryByText('未校验答案')).not.toBeInTheDocument()
  expect(await screen.findByText(/本轮输出未完成/)).toBeInTheDocument()
})

it('closes on pre-model retrieval timeout without an extra failed-output notice', async () => {
  const stream = connection()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(stream.response))
  render(<ModelStream url="/events" requestId="request" active />)
  await act(async () => stream.push(event(1, { request_id: 'request', category: 'retrieval_timeout' }, 'failed')))
  await waitFor(() => expect(stream.cancelled).toHaveBeenCalled())
  expect(screen.queryByText(/本轮输出未完成/)).not.toBeInTheDocument()
})

it('does not reconnect after a permission error', async () => {
  vi.useFakeTimers()
  const fetchMock = vi.fn().mockResolvedValue(new Response('', { status: 403 }))
  vi.stubGlobal('fetch', fetchMock)
  render(<ModelStream url="/events" requestId="request" active />)
  await act(async () => { await vi.advanceTimersByTimeAsync(30000) })
  expect(fetchMock).toHaveBeenCalledTimes(1)
  expect(screen.getByText(/实时输出连接不可用/)).toBeInTheDocument()
})

it('clears a reconnect notice when the next event is completion without another token', async () => {
  vi.useFakeTimers(); vi.spyOn(Math, 'random').mockReturnValue(.5)
  const first = connection(), second = connection()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(first.response).mockResolvedValueOnce(second.response))
  render(<ModelStream url="/events" requestId="request" active />)
  await act(async () => { await vi.advanceTimersByTimeAsync(0); first.end(); await vi.advanceTimersByTimeAsync(500) })
  expect(screen.getByText(/正在恢复/)).toBeInTheDocument()
  await act(async () => { second.push(event(1, { request_id: 'request' }, 'completed')); await vi.advanceTimersByTimeAsync(0) })
  expect(screen.queryByText(/正在恢复/)).not.toBeInTheDocument()
})

it('follows the bottom of the local history but preserves a user scroll upward', async () => {
  const stream = connection(); vi.stubGlobal('fetch', vi.fn().mockResolvedValue(stream.response))
  const view = render(<div style={{ overflowY: 'auto' }}><ModelStream url="/events" requestId="request" active /></div>)
  const history = view.container.firstElementChild as HTMLElement
  let height = 500
  Object.defineProperties(history, { clientHeight: { value: 100 }, scrollHeight: { get: () => height } })
  await act(async () => stream.push(event(1, delta('第一段'))))
  expect(history.scrollTop).toBe(500)
  history.scrollTop = 10; fireEvent.scroll(history)
  height = 800
  await act(async () => stream.push(event(2, delta('第二段'))))
  expect(history.scrollTop).toBe(10)
})

it.each([
  ['{"answer":"中文', '中文'],
  ['{"nested":{"answer":"错误"},"answer":"正确', '正确'],
  ['{"source_ids":["S1"],"answer":"line\\nnext', 'line\nnext'],
  ['{"answer":"quote\\"x', 'quote"x'],
  ['{"answer":"\\u4e2d\\u6587', '中文'],
  ['{"answer":"before\\u4e', 'before'],
  ['{"answer":"tail\\', 'tail'],
  ['{"answer":"\\uD83D', ''],
  ['{"answer":"\\uD83D\\uDE00', '😀'],
  ['```json\n{"answer":"fenced', 'fenced'],
  ['{"metadata":{"answer":"hidden"}}', ''],
])('projects a partial JSON answer from %s', (input, expected) => {
  expect(answerPrefix(input)).toBe(expected)
})
