import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { MonitorHttpError, MonitorProtocolError, retryDelay, SseParser } from '../api/monitor'
import { MarkdownContent } from './MarkdownContent'
import { answerPrefix } from './modelStreamText'
import './ModelStream.css'

type Piece = { call_id: string; format: 'text' | 'json'; reasoning: string; content: string }
type Props = { url: string; requestId?: string; runId?: string; active: boolean; sourcesOnly?: boolean }
const object = (value: unknown): value is Record<string, unknown> => value !== null && typeof value === 'object' && !Array.isArray(value)
const terminal = new Set(['completed', 'failed', 'interrupted', 'cancelled', 'timed_out'])

/** A different turn owns a fresh component, even when a caller omits its React key. */
export function ModelStream(props: Props) {
  return <StreamSession key={JSON.stringify([props.url, props.requestId, props.runId])} {...props} />
}

function StreamSession({ url, requestId, runId, active, sourcesOnly }: Props) {
  const [pieces, setPieces] = useState<Piece[]>([])
  const [notice, setNotice] = useState('')
  const [failed, setFailed] = useState(false)
  const element = useRef<HTMLElement>(null)
  const scrolling = useRef<HTMLElement | null>(null)
  const follow = useRef(true)
  const stop = useRef<(() => void) | undefined>(undefined)

  useEffect(() => {
    let parent = element.current?.parentElement
    while (parent && !/(auto|scroll)/.test(getComputedStyle(parent).overflowY)) parent = parent.parentElement
    if (!parent || parent === document.body || parent === document.documentElement) return
    scrolling.current = parent
    const onScroll = () => { follow.current = parent.scrollHeight - parent.clientHeight - parent.scrollTop < 48 }
    onScroll(); parent.addEventListener('scroll', onScroll, { passive: true })
    return () => { parent.removeEventListener('scroll', onScroll); scrolling.current = null }
  }, [])
  useLayoutEffect(() => {
    const parent = scrolling.current
    if (follow.current && parent && parent.clientHeight > 0) parent.scrollTop = parent.scrollHeight
  }, [pieces, notice])

  useEffect(() => {
    if (!requestId && !runId) return
    let stopped = false, cursor = '0', failures = 0, total = 0
    let controller: AbortController | undefined
    let reader: ReadableStreamDefaultReader<Uint8Array> | undefined
    let timer: ReturnType<typeof setTimeout> | undefined
    const calls = new Map<string, Piece>()
    const close = () => {
      stopped = true; clearTimeout(timer); controller?.abort()
      void reader?.cancel().catch(() => {})
    }
    stop.current = close

    async function connect() {
      if (stopped) return
      controller = new AbortController()
      try {
        const response = await fetch(url, {
          signal: controller.signal,
          headers: { Accept: 'text/event-stream', 'Last-Event-ID': cursor },
        })
        if (stopped) { await response.body?.cancel().catch(() => {}); return }
        if (!response.ok) throw new MonitorHttpError(response)
        if (!response.body || !response.headers.get('Content-Type')?.includes('text/event-stream')) throw new MonitorProtocolError('实时输出响应无效。')
        reader = response.body.getReader()
        const parser = new SseParser(event => {
          if (stopped || !/^\d+$/.test(event.id) || BigInt(event.id) <= BigInt(cursor)) return
          const row: unknown = JSON.parse(event.data)
          if (!object(row)) throw new MonitorProtocolError('实时输出事件无效。')
          const data = object(row.payload) ? row.payload : row
          cursor = event.id
          if (requestId ? data.request_id !== requestId : (row.run_id ?? data.run_id) !== runId) return
          if (event.event === 'model_stream') {
            if (data.redacted === true) {
              calls.clear(); setPieces([]); setNotice('当前材料不可访问，输出已隐藏。'); close(); return
            }
            if (typeof data.call_id !== 'string' || typeof data.reasoning !== 'string' || typeof data.content !== 'string' || !['text', 'json'].includes(String(data.format))) throw new MonitorProtocolError('实时输出片段无效。')
            total += data.reasoning.length + data.content.length
            if (total > 8_000_000 || (!calls.has(data.call_id) && calls.size >= 32)) throw new MonitorProtocolError('实时输出超过展示上限，请查看最终回复。')
            const previous = calls.get(data.call_id)
            calls.set(data.call_id, {
              call_id: data.call_id, format: data.format as Piece['format'],
              reasoning: (previous?.reasoning ?? '') + data.reasoning,
              content: (previous?.content ?? '') + data.content,
            })
            setPieces([...calls.values()]); setNotice(''); failures = 0
          }
          if (terminal.has(event.event)) {
            if (event.event === 'completed') setNotice('')
            else {
              setFailed(true)
              // No model output was started. The turn itself explains this failure.
              setNotice(data.category === 'retrieval_timeout' ? '' : '本轮输出未完成，请查看对话状态后重试。')
            }
            close()
          }
        })
        while (!stopped) {
          const next = await reader.read()
          if (next.done) { parser.finish(); break }
          parser.push(next.value)
        }
        if (!stopped) throw new Error('stream disconnected')
      } catch (error) {
        if (stopped) return
        controller?.abort(); await reader?.cancel().catch(() => {})
        if (error instanceof MonitorHttpError && error.status >= 400 && error.status < 500 && error.status !== 429) {
          setPieces([]); setNotice('实时输出连接不可用，请刷新确认状态。'); close(); return
        }
        if (error instanceof MonitorProtocolError || error instanceof SyntaxError) {
          setFailed(true); setNotice(error.message); close(); return
        }
        setNotice('实时输出连接中断，正在恢复…')
        timer = setTimeout(() => void connect(), retryDelay(failures++, Math.random, error instanceof MonitorHttpError ? error.retryAfterMs : undefined))
      }
    }
    void connect()
    return close
  }, [url, requestId, runId])

  useEffect(() => {
    if (active) return
    // Allow the committed terminal event/final fragments to arrive, then release a stale subscriber.
    const timer = setTimeout(() => stop.current?.(), 5000)
    return () => clearTimeout(timer)
  }, [active])

  const latest = pieces.at(-1)
  const draft = latest?.format === 'json' ? answerPrefix(latest.content) : latest?.content
  const hasReasoning = pieces.some(piece => piece.reasoning)
  return <section ref={element} className="model-stream" aria-label="模型实时输出" hidden={!hasReasoning && !(active && draft && !failed) && !notice}>
    {hasReasoning && <details open={active}>
      <summary>思考过程</summary>
      {pieces.map((piece, index) => piece.reasoning && <div className="model-stream-thought" key={piece.call_id}>
        <small>第 {index + 1} 次模型调用</small>
        <div>{piece.reasoning}</div>
      </div>)}
    </details>}
    {active && draft && !failed && <div className="model-stream-answer">
      <small>回答生成中 · 最终结果待校验</small>
      <MarkdownContent sourcesOnly={sourcesOnly}>{draft}</MarkdownContent>
    </div>}
    {notice && <small aria-live="polite">{notice}</small>}
  </section>
}
