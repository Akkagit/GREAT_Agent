import { type FormEvent, type ReactNode, useEffect, useRef, useState } from 'react'
import type { ConversationModel, ConversationSettings, ProposalTimings } from '../api/types'
import { Button, Dropdown, Input } from 'antd'
import './ChatPanel.css'
import { MarkdownContent } from './MarkdownContent'
import { handleChatKeyDown } from './chatKeyboard'

export interface ChatMessage { id?: string; requestId?: string; role: 'user' | 'assistant'; text: string; cardId?: string }
export interface ChatProgress {
  status: 'generating' | 'completed' | 'cancelled' | 'failed'
  elapsedMs: number
  timings?: Partial<ProposalTimings>
  requestId?: string
  errorMessage?: string
}

interface ChatPanelProps {
  messages: ChatMessage[]
  busy: boolean
  onSend: (message: string) => Promise<void | false>
  progress?: ChatProgress | null
  onCancel?: () => void
  renderCard?: (id: string) => ReactNode
  readOnly?: boolean
  executionReady?: boolean
  stream?: ReactNode
  title?: string
  draftKey?: string
  actions?: ReactNode
  skillControls?: ReactNode
  skillBlocked?: boolean
  controls?: { models:ConversationModel[];settings:ConversationSettings;setSettings:(value:ConversationSettings)=>void;selected?:ConversationModel;modelLoading?:boolean;modelError?:string|null }
}

export function ChatPanel({ messages, busy, onSend, progress, onCancel, renderCard, readOnly, executionReady, stream, title='新对话', draftKey='default', actions, controls, skillControls, skillBlocked }: ChatPanelProps) {
  const [message, setMessage] = useState('')
  // Keep unsent drafts with their conversation while browsing history.
  const drafts = useRef(new Map<string,string>())
  const previousDraftKey = useRef(draftKey)
  useEffect(() => {
    // Hydration gives the initial draft its durable identity without losing typing.
    if(previousDraftKey.current==='loading' && draftKey!=='loading' && !drafts.current.has(draftKey)){
      drafts.current.set(draftKey,drafts.current.get('loading') ?? '')
      drafts.current.delete('loading')
    }
    previousDraftKey.current=draftKey
    setMessage(drafts.current.get(draftKey) ?? '')
  }, [draftKey])
  function edit(value:string) { drafts.current.set(draftKey,value);setMessage(value) }
  const history = useRef<HTMLDivElement>(null)
  useEffect(() => { if (history.current) history.current.scrollTop = history.current.scrollHeight }, [messages])

  const modelBlocked = controls?.modelLoading || !!controls?.modelError
  async function submit(event: FormEvent) {
    event.preventDefault()
    const trimmed = message.trim()
    if (!trimmed || busy || skillBlocked || modelBlocked) return
    edit('')
    const accepted = await onSend(trimmed)
    if (accepted === false) {
      const key = draftKey === 'loading' ? previousDraftKey.current : draftKey
      if (!drafts.current.get(key)) {
        drafts.current.set(key, message)
        if (previousDraftKey.current === key) setMessage(message)
      }
    }
  }

  return (
    <section className="chat-panel" aria-label="对话">
      <header className="panel-heading">
        <h2>{title}</h2>{actions}
      </header>
      <div className="chat-history" aria-live="polite" ref={history}>
        {messages.length === 0 ? (
          <div className="empty-message">
            <strong>有什么想了解的？</strong>
          </div>
        ) : messages.map((item, index) => (
          <div className={`chat-bubble ${item.role}`} key={item.id ?? `${item.role}-${index}`}>
            <span>{item.role === 'user' ? '你' : 'Agent'}</span>
            {item.role === 'assistant'
              ? <MarkdownContent className="chat-message-text">{item.text}</MarkdownContent>
              : <p className="chat-message-text">{item.text}</p>}
            {item.cardId && renderCard?.(item.cardId)}
          </div>
        ))}
        {stream}
      </div>
      <form className="composer" onSubmit={submit}>
        <Input.TextArea aria-label="Message" value={message} onChange={(event) => edit(event.target.value)} onKeyDown={event => handleChatKeyDown(event, edit)} placeholder="输入问题或需求…" autoSize={{ minRows: 2, maxRows: 10 }} />
        {progress && <div className="chat-request-status">
          <p role="status">{progress.status === 'generating'
            ? `正在回复，已等待 ${Math.floor(progress.elapsedMs / 1000)} 秒`
            : progress.status === 'cancelled' ? '已取消等待；服务端可能已处理，请查看记录和实验进度确认结果。'
            : progress.status === 'failed' ? '回复失败，请查看详情'
            : `回复已完成，用时 ${(progress.elapsedMs / 1000).toFixed(1)} 秒`}</p>
          {progress.status === 'failed' && <>{progress.errorMessage && <p>{progress.errorMessage}</p>}{progress.requestId && <small>请求编号：{progress.requestId}</small>}</>}
          {progress.status === 'completed' && progress.timings && <details className="chat-timings">
            <summary>耗时明细</summary>
            <dl>{([
              ['读取计划', progress.timings.plan_load_ms],
              ['模型请求（含网络与生成）', progress.timings.model_request_ms],
              ['校验与差异计算', progress.timings.validation_ms],
              ['API 总耗时', progress.timings.api_total_ms],
              ['浏览器往返', progress.elapsedMs],
            ] as const).map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{((value ?? 0) / 1000).toFixed(3)} 秒</dd></div>)}</dl>
            {progress.requestId && <small>请求编号：{progress.requestId}</small>}
          </details>}
        </div>}
        {controls?.modelError && <p role="alert" style={{ color: '#b54708' }}>{controls.modelError}</p>}
        <div className="chat-composer-toolbar">
          <div className="chat-composer-options">
            {skillControls}
            {controls && <>
              <Dropdown trigger={['click']} disabled={busy} menu={{selectable:true,selectedKeys:[controls.selected?.id ?? controls.settings.model_profile_id],items:controls.models.map(model=>({key:model.id,label:model.name,disabled:!model.configured})),onClick:({key})=>controls.setSettings({...controls.settings,model_profile_id:key})}}>
                <Button type="text" size="small" aria-label="主模型" disabled={busy}>{controls.selected?.name ?? (controls.modelError ? '模型不可用' : '主模型')}<span aria-hidden="true">⌄</span></Button>
              </Dropdown>
              <Dropdown trigger={['click']} disabled={busy} menu={{selectable:true,selectedKeys:[controls.settings.analysis_depth],items:[{key:'quick',label:'快速'},{key:'deep',label:'深入'}],onClick:({key})=>controls.setSettings({...controls.settings,analysis_depth:key as 'quick'|'deep'})}}>
                <Button type="text" size="small" aria-label="分析深度" disabled={busy}>{controls.settings.analysis_depth==='deep'?'深入':'快速'}<span aria-hidden="true">⌄</span></Button>
              </Dropdown>
            </>}
            {(readOnly || executionReady) && <span className="chat-plan-status">计划已锁定</span>}
          </div>
          {progress?.status === 'generating' && onCancel
            ? <Button aria-label="取消回复" shape="circle" htmlType="button" onClick={onCancel}><span aria-hidden="true">■</span></Button>
            : <Button aria-label={busy ? '正在回复…' : '发送'} shape="circle" type="primary" disabled={busy || skillBlocked || modelBlocked || !message.trim()} htmlType="submit"><span aria-hidden="true">↑</span></Button>}
        </div>
      </form>
    </section>
  )
}
