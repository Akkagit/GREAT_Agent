import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Dropdown, Input, Tag } from 'antd'
import { ApiError } from '../api/client'
import { knowledgeChatApi, knowledgeConversationEventsUrl, uniqueCitationPages } from '../api/knowledgeChat'
import type { KnowledgeBinding, KnowledgeCitation, KnowledgeConversation, KnowledgeFormulaTranscription, KnowledgeMessage, KnowledgeModelProfile, KnowledgeRetrievalSummary, KnowledgeSourceSelection } from '../api/knowledgeChat'
import type { RenamedTitle } from '../api/types'
import type { WebCitation } from '../api/knowledgeChat'
import { publicRetrieval, retrievalLabel, terminalKnowledgeStages, watchKnowledgeProgress } from '../monitoring/knowledgeProgress'
import { MarkdownContent } from './MarkdownContent'
import { cloudModelSelection } from './cloudModelSelection'
import { ModelStream } from './ModelStream'
import { RenameTitleButton } from './RenameTitleButton'
import { useTitleEdits } from './useTitleEdits'
import { ZoteroReportSave } from './ZoteroReportSave'
import { ZoteroResearchResults } from './ZoteroResearchResults'
import { handleChatKeyDown } from './chatKeyboard'

const stageLabels: Record<string, string> = { queued: '等待处理', started: '正在准备检索', retrieving: '正在检索文献', retrieval: '正在检索文献', generating: '模型正在生成回答', generation: '模型正在生成回答', completed: '已完成', failed: '生成失败', cancelled: '已停止', interrupted: '回答已中断', timed_out: '回答超时' }
const messageOf = (error: unknown) => error instanceof Error ? error.message : '请求失败，请重试。'
import { SkillSelector } from './SkillSelector'
import { useSkillSelection } from './useSkillSelection'

// Conversation details can carry an older summary; only a matching receipt owns this turn.
function snapshotRetrieval(value: KnowledgeConversation, baseId: string, requestId?: string) {
  const summary = publicRetrieval(value.retrieval_summary, baseId)
  return requestId && summary?.request_id !== requestId ? undefined : summary
}

const draftStore = new Map<string, string>()
function readDraft(key: string) { try { return sessionStorage.getItem(`knowledge-draft:${key}`) ?? draftStore.get(key) ?? '' } catch { return draftStore.get(key) ?? '' } }
function writeDraft(key: string, value: string) { draftStore.set(key, value); try { sessionStorage.setItem(`knowledge-draft:${key}`, value) } catch { /* Draft stays in memory when storage is unavailable. */ } }
function readDepth(key: string): 'quick' | 'deep' { try { return sessionStorage.getItem(`knowledge-depth:${key}`) === 'deep' ? 'deep' : 'quick' } catch { return 'quick' } }
function writeDepth(key: string, value: 'quick' | 'deep') { try { sessionStorage.setItem(`knowledge-depth:${key}`, value) } catch { /* Optional preference storage. */ } }

function WebReference({ source }: { source: WebCitation }) {
  let url: URL
  try { url = new URL(source.url) } catch { return null }
  if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password || url.port ||
    source.host !== url.hostname || !/^(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]+$/.test(url.hostname) ||
    /\.(local|localhost|internal|lan|home|arpa)$/.test(url.hostname)) return null
  const academic = source.type === 'academic_citation'
  if (academic && (!/^A[1-4]$/.test(source.source_id) || url.protocol !== 'https:' || !['doi.org','openalex.org'].includes(url.hostname))) return null
  if (!academic && !/^W[1-5]$/.test(source.source_id)) return null
  const label = academic ? '学术论文' : '网页来源'
  return <div className={'kw-web-source' + (academic ? ' kw-paper-source' : '')}>
    <small className="kw-kind">{label}</small>
    <a href={url.href} target="_blank" rel="noopener noreferrer" title={url.href}>[{source.source_id}] {source.title} ↗</a>
    <small>{academic ? ['OpenAlex', source.authors, source.venue, source.published_at, source.doi && 'DOI ' + source.doi].filter(Boolean).join(' · ')
      : source.host + (source.published_at ? ' · 发布于 ' + source.published_at : '')} · 检索于 {new Date(source.retrieved_at).toLocaleDateString()}</small>
    {source.snippet ? <details><summary>{academic ? '论文摘要' : '搜索摘要'}</summary><p>{source.snippet}</p></details>
      : <small>仅有题录，未获取摘要。</small>}
  </div>
}

function validFormula(value: unknown, citation: KnowledgeCitation): value is KnowledgeFormulaTranscription {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const formula = value as Record<string, unknown>
  return typeof formula.latex === 'string' && Boolean(formula.latex.trim()) && formula.latex.length <= 12000
    && typeof formula.equation_number === 'string' && Boolean(formula.equation_number.trim().replace(/^\((.*)\)$/, '$1').trim())
    && Number.isSafeInteger(formula.page_index) && Number(formula.page_index) >= 0
    && Array.isArray(formula.bbox) && formula.bbox.length === 4 && formula.bbox.every(item => typeof item === 'number' && Number.isFinite(item)) && formula.bbox[2] > formula.bbox[0] && formula.bbox[3] > formula.bbox[1]
    && typeof formula.source_sha256 === 'string' && /^[a-f\d]{64}$/i.test(formula.source_sha256) && typeof citation.source_sha256 === 'string' && formula.source_sha256.toLowerCase() === citation.source_sha256.toLowerCase()
    && typeof formula.image_sha256 === 'string' && /^[a-f\d]{64}$/i.test(formula.image_sha256)
    && typeof formula.model === 'string' && Boolean(formula.model.trim())
    && (formula.status === 'locally_reviewed' || formula.status === 'machine_transcription')
}

function messageFormulas(message: KnowledgeMessage) {
  const formulas = new Map<string, { formula: KnowledgeFormulaTranscription; citation: KnowledgeCitation; number: string }>()
  if (message.role !== 'assistant') return []
  for (const citation of message.blocks) {
    if (citation.type !== 'citation' || citation.available === false || !Array.isArray(citation.formula_transcriptions)) continue
    for (const formula of citation.formula_transcriptions) {
      if (!validFormula(formula, citation)) continue
      const number = formula.equation_number.trim().replace(/^\((.*)\)$/, '$1').trim()
      const key = `${formula.source_sha256.toLowerCase()}:${formula.page_index}:${number}`
      const previous = formulas.get(key)
      if (!previous || (previous.formula.status !== 'locally_reviewed' && formula.status === 'locally_reviewed')) formulas.set(key, { formula, citation, number })
    }
  }
  return [...formulas.entries()]
}

interface Props {
  baseId: string; baseName?: string; scopeLabel?: string; scopeLoading?: boolean; chatId?: string; binding: Omit<KnowledgeBinding, 'binding_revision'>
  profiles: KnowledgeModelProfile[]; serviceEnabled?: boolean; onModelChange: (id: string) => void
  onRestoreBinding: (binding: KnowledgeBinding) => void; onCreated: (conversation: KnowledgeConversation) => void
  onSource: (source: KnowledgeSourceSelection | null) => void
  newDraftId?: string; onUpdated?: (conversation: KnowledgeConversation) => void; onNew?: () => void
  onTitleRenamed?: (result: RenamedTitle) => void
  documentTitles?: ReadonlyMap<string, string>
}
export function KnowledgeChat({ baseId, baseName, scopeLabel, scopeLoading, chatId, binding, profiles, serviceEnabled, onModelChange, onRestoreBinding, onCreated, onSource, newDraftId = 'new', onUpdated, onNew, onTitleRenamed, documentTitles }: Props) {
  const { titles, rememberTitle } = useTitleEdits()
  const [conversation, setConversation] = useState<KnowledgeConversation | null>(null)
  const [searchOn, setSearchOn] = useState(false)
  const [academicOn, setAcademicOn] = useState(false)
  const skills = useSkillSelection('knowledge', chatId, baseId + ':' + newDraftId)
  const [draft, setDraft] = useState(() => readDraft(`${baseId}:${chatId ?? newDraftId}`))
  const [analysisDepth, setAnalysisDepth] = useState<'quick' | 'deep'>(() => readDepth(`${baseId}:${chatId ?? newDraftId}`))
  const [loading, setLoading] = useState(Boolean(chatId))
  const [busy, setBusy] = useState(false)
  const [pendingQuestion, setPendingQuestion] = useState<{ text: string; requestId: string; baseId: string; chatId?: string } | null>(null)
  const [streamRequestId, setStreamRequestId] = useState<string>()
  const [streamAttempt, setStreamAttempt] = useState(0)
  const [error, setError] = useState<string | null>(null)
  const [errorRequestId, setErrorRequestId] = useState<string>()
  const [stage, setStage] = useState('')
  const [retrieval, setRetrievalSummary] = useState<KnowledgeRetrievalSummary>()
  function setRetrieval(summary: KnowledgeRetrievalSummary | undefined) {
    // A legacy polling snapshot must not erase this turn's explicit tool action.
    setRetrievalSummary(previous => summary && previous?.action === 'zotero_collections'
      && previous.request_id && previous.request_id === summary.request_id
      ? { ...summary, action: previous.action } : summary)
  }
  const [mode, setMode] = useState<string | undefined>()
  const [testNotice, setTestNotice] = useState('')
  const [testing, setTesting] = useState(false)
  const identity = useRef('')
  const current = useRef<KnowledgeConversation | null>(null)
  const scope = useRef<AbortController | null>(null)
  const turn = useRef<{ controller: AbortController; requestId: string; conversationId: string; message: string } | null>(null)
  const retry = useRef<{ message: string; requestId: string; binding: string } | null>(null)
  const latestRequestId = useRef<string | undefined>(undefined)
  const requestGeneration = useRef(0)
  const draftKey = useRef(`${baseId}:${chatId ?? newDraftId}`)
  const messageList = useRef<HTMLDivElement | null>(null)
  const composer = useRef<HTMLFormElement | null>(null)
  const onUpdatedRef = useRef(onUpdated)
  const { selected: profile, warning } = cloudModelSelection(profiles, binding.model_profile_id, serviceEnabled)
  const capabilities = Array.isArray(profile?.capabilities) ? profile.capabilities : []
  const privateSearch = conversation?.visibility !== 'shared' && !!profile?.configured
  const canSearch = privateSearch && capabilities.includes(baseId ? 'joint_search' : 'web_search')
  const canAcademic = privateSearch && capabilities.includes('academic_search')
  const webSearch = canSearch && searchOn
  const academicSearch = canAcademic && academicOn
  const searching = webSearch || academicSearch

  useEffect(() => { onUpdatedRef.current = onUpdated }, [onUpdated])
  useEffect(() => {
    const key = `${baseId}:${chatId ?? newDraftId}`
    // A newly created conversation becomes the routed conversation without interrupting its first turn.
    if (chatId && current.current?.id === chatId && (current.current.binding.base_id ?? '') === baseId) {
      setPendingQuestion(value => value ? { ...value, chatId } : value)
      if (draftKey.current !== key) { writeDraft(key, readDraft(draftKey.current)); writeDepth(key, readDepth(draftKey.current)); writeDraft(draftKey.current, ''); draftKey.current = key }
      const controller = new AbortController(); scope.current = controller
      return () => controller.abort()
    }
    identity.current = key
    setSearchOn(false)
    setAcademicOn(false)
    requestGeneration.current++
    latestRequestId.current = undefined
    const controller = new AbortController(); scope.current = controller
    if (turn.current && !readDraft(draftKey.current)) writeDraft(draftKey.current, turn.current.message)
    turn.current?.controller.abort(); turn.current = null; retry.current = null
    current.current = null; setConversation(null); setError(null); setErrorRequestId(undefined); setBusy(false); setPendingQuestion(null); setMode(undefined); setStage(''); setRetrieval(undefined); setTesting(false); setTestNotice('')
    setStreamRequestId(undefined)
    setStreamAttempt(0)
    draftKey.current = key; setDraft(readDraft(key)); setAnalysisDepth(readDepth(key)); setLoading(Boolean(chatId))
    if (!chatId) composer.current?.querySelector('textarea')?.focus()
    if (chatId) knowledgeChatApi.get(chatId, controller.signal).then(value => {
      if (controller.signal.aborted) return
      if ((value.binding.base_id ?? '') !== baseId) { setError('此对话不属于当前文献库，请从当前库的历史对话重新选择。'); setLoading(false); return }
      current.current = value; setConversation(value); onRestoreBinding(value.binding); onUpdatedRef.current?.(value)
      latestRequestId.current = [...value.messages].reverse().find(message => message.request_id)?.request_id
      const summary = snapshotRetrieval(value, baseId, latestRequestId.current)
      setMode(summary?.mode ?? value.retrieval_mode); setStage(value.stage ?? ''); setRetrieval(summary); setLoading(false)
    }).catch(error => { if (!controller.signal.aborted) { setError(messageOf(error)); setLoading(false) } })
    return () => { controller.abort() }
  }, [baseId, chatId, newDraftId, onRestoreBinding])
  useEffect(() => () => { if (turn.current && !readDraft(draftKey.current)) writeDraft(draftKey.current, turn.current.message); scope.current?.abort(); turn.current?.controller.abort() }, [])
  useEffect(() => { if (messageList.current) messageList.current.scrollTop = messageList.current.scrollHeight }, [conversation?.messages.length, pendingQuestion])

  const activeId = conversation?.active_run_id
  const conversationId = conversation?.id
  useEffect(() => {
    if (!conversationId || (!busy && !activeId)) return
    const controller = new AbortController(); let timer: number | undefined
    const requestId = turn.current?.requestId ?? latestRequestId.current
    const generation = requestGeneration.current
    const close = watchKnowledgeProgress(conversationId, { baseId, requestId, runId: activeId ?? undefined, signal: controller.signal, onProgress: (nextStage, summary) => {
      if (controller.signal.aborted || requestGeneration.current !== generation) return
      setStage(nextStage)
      if (summary) { setRetrieval(summary); if (summary.mode) setMode(summary.mode) }
      if (terminalKnowledgeStages.has(nextStage)) {
        window.clearTimeout(timer)
        if (!busy && current.current) { const value = { ...current.current, active_run_id: null, stage: nextStage }; current.current = value; setConversation(value) }
        const owner = identity.current, signal = scope.current?.signal
        void knowledgeChatApi.get(conversationId, signal).then(value => {
          if (signal?.aborted || identity.current !== owner || requestGeneration.current !== generation) return
          if (!requestId || value.messages.some(message => message.request_id === requestId)) {
            current.current = { ...value, active_run_id: null }; setConversation(current.current); onUpdatedRef.current?.(current.current)
          }
          const summary = snapshotRetrieval(value, baseId, requestId)
          if (summary) { setRetrieval(summary); if (summary.mode) setMode(summary.mode) }
        }).catch(() => {})
      }
    } })
    async function poll() {
      try {
        const value = await knowledgeChatApi.get(conversationId!, controller.signal)
        if (controller.signal.aborted || requestGeneration.current !== generation) return
        if (activeId && value.active_run_id && value.active_run_id !== activeId) return
        // A pre-send historical snapshot must not overwrite this turn's events.
        if (requestId && !value.messages.some(item => item.request_id === requestId)) { timer = window.setTimeout(() => void poll(), 1500); return }
        setStage(value.stage ?? '')
        const summary = snapshotRetrieval(value, baseId, requestId)
        if (summary) { setRetrieval(summary); if (summary.mode) setMode(summary.mode) }
        if (!busy && !value.active_run_id) { current.current = value; setConversation(value); onUpdatedRef.current?.(value); setMode(value.retrieval_mode); return }
      } catch { if (controller.signal.aborted) return }
      timer = window.setTimeout(() => void poll(), 1500)
    }
    timer = window.setTimeout(() => void poll(), 1500)
    return () => { close(); controller.abort(); window.clearTimeout(timer) }
  }, [baseId, conversationId, activeId, busy])

  function edit(value: string) { setDraft(value); writeDraft(draftKey.current, value) }
  // This explicit shortcut is answered by the server without a model request.
  const directoryShortcut = draft.trim() === '查看已连接 Zotero 文献库的目录结构'
  const legacyShortcut = directoryShortcut && serviceEnabled === undefined && !!profile
  const canAnswer = !scopeLoading && (!warning || legacyShortcut)
  function restoreQuestion(message: string) { if (!readDraft(draftKey.current)) edit(message) }
  async function send(messageOverride?: string) {
    const message = messageOverride ?? draft.trim()
    if (skills.busy || skills.error || loading || busy || conversation?.active_run_id || !message || !canAnswer) return
    const controller = new AbortController(), owner = identity.current
    const bindingKey = JSON.stringify({ ...binding, analysis_depth: analysisDepth, skill_ids: skills.ids, webSearch, academicSearch })
    const requestId = retry.current?.message === message && retry.current.binding === bindingKey ? retry.current.requestId : crypto.randomUUID()
    const generation = ++requestGeneration.current
    latestRequestId.current = requestId
    retry.current = { message, requestId, binding: bindingKey }
    turn.current = { controller, requestId, conversationId: current.current?.id ?? '', message }
    setBusy(true); setPendingQuestion({ text: message, requestId, baseId, chatId }); if (!messageOverride) edit(''); setError(null); setErrorRequestId(undefined); setStage('started'); setRetrieval(undefined); setMode(undefined)
    setStreamRequestId(requestId)
    // An uncertain POST can reuse its idempotency key after the old subscriber closed.
    setStreamAttempt(value => value + 1)
    let chat = current.current
    let keepQuestion = false
    try {
      if (!chat) {
        chat = await knowledgeChatApi.create(binding, controller.signal)
        if (controller.signal.aborted || identity.current !== owner) return
        await skills.bindCreated(chat.id)
        if (controller.signal.aborted || identity.current !== owner) return
        current.current = chat; setConversation(chat); onCreated(chat)
      } else if (chat.binding.scope_mode !== binding.scope_mode || chat.binding.model_profile_id !== binding.model_profile_id || JSON.stringify([...chat.binding.document_ids].sort()) !== JSON.stringify([...binding.document_ids].sort())) {
        chat = await knowledgeChatApi.bind(chat.id, { expected_revision: chat.binding.binding_revision, scope_mode: binding.scope_mode, document_ids: binding.document_ids, model_profile_id: binding.model_profile_id }, controller.signal)
        if (controller.signal.aborted || identity.current !== owner) return
        current.current = chat; setConversation(chat); onSource(null)
      }
      turn.current = { controller, requestId, conversationId: chat.id, message }
      const result = await knowledgeChatApi.send(chat.id, message, requestId, controller.signal, analysisDepth, skills.ids, webSearch, academicSearch)
      if (controller.signal.aborted || identity.current !== owner || result.conversation_id !== chat.id || result.request_id !== requestId) return
      const updated = { ...chat, title: result.conversation_title || chat.title, active_run_id: null, stage: result.status, retrieval_summary: result.retrieval_summary, messages: [...chat.messages.filter(item => item.request_id !== requestId && item.id !== result.user_message?.id && item.id !== result.assistant_message?.id), ...[result.user_message, result.assistant_message].filter(item => item != null)] }
      onUpdatedRef.current?.(updated)
      current.current = updated; setConversation(updated); setStage(result.status); setMode(result.retrieval_mode ?? (typeof result.timings?.retrieval_mode === 'string' ? result.timings.retrieval_mode : undefined))
      if (result.retrieval_summary) setRetrieval(publicRetrieval(result.retrieval_summary, baseId))
      if (result.status === 'completed') { retry.current = null }
      else { restoreQuestion(message); if (['failed', 'interrupted', 'cancelled', 'timed_out'].includes(result.status)) retry.current = null; setError(stageLabels[result.status] ?? '回答未完成，请检查状态后重试。'); setErrorRequestId(requestId) }
      if (!result.retrieval_summary) void knowledgeChatApi.get(chat.id, controller.signal).then(value => {
        if (controller.signal.aborted || identity.current !== owner || requestGeneration.current !== generation) return
        const summary = snapshotRetrieval(value, baseId, requestId)
        if (summary) { setRetrieval(summary); if (summary.mode) setMode(summary.mode) }
      }).catch(() => {})
    } catch (error) {
      if (!controller.signal.aborted && identity.current === owner) {
        // Only the server's matching terminal model error closes this request; a proxy 502 remains uncertain.
        if (error instanceof ApiError && error.status === 502 && error.code === 'model_proposal_error' && error.requestId === requestId) retry.current = null
        let recovered = false
        keepQuestion = true
        try {
          const value = chat ? await knowledgeChatApi.get(chat.id, controller.signal) : null
          if (controller.signal.aborted || identity.current !== owner || requestGeneration.current !== generation) return
          const messages = value?.messages.filter(item => item.request_id === requestId) ?? []
          if (value && value.id === chat?.id && messages.length) {
            current.current = value; setConversation(value); onUpdatedRef.current?.(value)
            keepQuestion = !messages.some(item => item.role === 'user')
            recovered = messages.some(item => item.role === 'assistant' && item.status === 'completed')
            const summary = snapshotRetrieval(value, baseId, requestId)
            if (summary) { setRetrieval(summary); if (summary.mode) setMode(summary.mode) }
          }
        } catch { /* Keep the local question and its error if recovery is unavailable. */ }
        if (controller.signal.aborted || identity.current !== owner || requestGeneration.current !== generation) return
        if (recovered) { retry.current = null; setStage('completed') }
        else { restoreQuestion(message); setStage('failed'); setError(messageOf(error)); setErrorRequestId(requestId) }
      }
    }
    finally { if (!controller.signal.aborted && identity.current === owner && requestGeneration.current === generation) { turn.current = null; if (!keepQuestion) setPendingQuestion(null); setBusy(false) } }
  }
  async function cancel() {
    const owner = identity.current, signal = scope.current?.signal
    const owned = turn.current
    const id = owned?.conversationId ?? conversation?.id
    const requestId = owned?.requestId ?? [...(conversation?.messages ?? [])].reverse().find(item => item.role === 'user')?.request_id
    if (!id || !requestId) { setError('正在恢复请求信息，请稍后重试停止。'); return }
    try {
      await knowledgeChatApi.cancel(id, requestId, signal)
      if (signal?.aborted || identity.current !== owner) return
      if (owned) restoreQuestion(owned.message)
      owned?.controller.abort(); turn.current = null; retry.current = null; setPendingQuestion(null); setBusy(false); setStage('cancelled')
      if (current.current) { const value = { ...current.current, active_run_id: null }; current.current = value; setConversation(value) }
    } catch (error) { if (!signal?.aborted && identity.current === owner) setError(messageOf(error)) }
  }
  async function testModel() {
    const owner = identity.current, signal = scope.current?.signal
    setTesting(true); setTestNotice('')
    try {
      const result = await knowledgeChatApi.testModel(binding.model_profile_id, signal)
      if (!signal?.aborted && identity.current === owner) setTestNotice(result.ok === true || result.status === 'ok' ? '模型连接测试通过。' : result.message ?? '模型连接未通过，请检查服务器配置。')
    } catch (error) { if (!signal?.aborted && identity.current === owner) setTestNotice(messageOf(error)) }
    finally { if (!signal?.aborted && identity.current === owner) setTesting(false) }
  }
  const modelRequestId = streamRequestId ?? [...(conversation?.messages ?? [])].reverse().find(message => message.role === 'user')?.request_id
  // Keep a single alert when the failed assistant message already contains the API error.
  const savedFailure = error && errorRequestId && conversation?.messages.find(message =>
    message.request_id === errorRequestId && message.role === 'assistant' && message.status === 'failed'
    && message.blocks.length === 1 && message.blocks[0].type === 'text' && message.blocks[0].text === error)
  const turnAlert = error && errorRequestId && <Alert type="error" title={`本轮回答未完成：${error}`} role="alert" />
  // Older servers attach the directory action before updating the generic mode.
  const retrievalMode = retrieval?.action === 'zotero_collections' ? 'zotero_tools' : retrieval?.mode ?? mode
  const title = (conversation && (titles.get(conversation.id) ?? conversation.custom_title ?? conversation.title)) || '新对话'

  function resultHeading(chat: KnowledgeConversation, message: KnowledgeMessage) {
    const name = (message.can_rename !== false && (titles.get(message.id) ?? message.custom_title))
      || (message.blocks.some(block => block.type === 'web_citation' || block.type === 'academic_citation') ? (baseId ? '联合检索回答' : '联网回答') : baseId ? '文献回答' : 'GREAT 回答')
    const canRename = chat.can_rename !== false && message.can_rename !== false && message.role === 'assistant' && message.status === 'completed'
    return <div className="rename-title-row">
      <h3>{name}{message.status !== 'completed' && <Tag>{stageLabels[message.status] ?? message.status}</Tag>}</h3>
      {canRename && <RenameTitleButton label="文献成果" title={name}
        onSave={async value => rememberTitle(await knowledgeChatApi.renameResult(chat.id, message.id, value))} />}
    </div>
  }

  return <section className="kw-chat" aria-label="文献对话">
    <header className="kw-chat-header">
      <div className="rename-title-row">
        <h2>{title}{conversation?.visibility === 'private' && <Tag>仅自己可见</Tag>}</h2>
        {conversation && conversation.can_rename !== false && <RenameTitleButton key={conversation.id} label="文献对话" title={title}
          onSave={async value => {
            const result = await knowledgeChatApi.renameConversation(conversation.id, value)
            rememberTitle(result)
            onTitleRenamed?.(result)
          }} />}
      </div>
      {onNew && <Button size="small" onClick={onNew}>新建对话</Button>}
    </header>
    {testNotice && <p role="status" className="kw-test-notice">{testNotice}</p>}
    {warning && !legacyShortcut && <Alert type="warning" role="alert" title={serviceEnabled === undefined && profile && !profile.configured ? '请在服务器配置模型凭据，再刷新模型列表。' : warning} />}
    {error && !errorRequestId && <Alert type="error" title={error} role="alert" />}
    <div className="kw-messages" ref={messageList} aria-live="polite" aria-busy={loading || busy}>
      {loading && <p role="status">正在恢复文献对话…</p>}
      {!loading && !busy && !conversation?.messages.length && !activeId && !error && <div className="research-welcome">
        <span className="great-mark" aria-hidden="true" />
        <h2>{baseId ? '想查阅哪些文献？' : '向 GREAT 提问'}</h2>
        <p>{baseId ? '选择文献和检索范围，提问后可从回答中的引用回到原文。' : '可以直接提问，也可以开启联网搜索，查看回答引用的网页。'}</p>
      </div>}
      {conversation?.messages.map(message => <article key={message.id} className={`kw-message kw-message-${message.role}`} aria-label={message.role === 'user' ? '你的问题' : '文献回答'}>{message.role !== 'user' && resultHeading(conversation, message)}
        {message === savedFailure ? turnAlert : message.blocks.map((block, index) => {
          if (block.type === 'web_citation' || block.type === 'academic_citation') return <WebReference key={index} source={block} />
          if (block.type === 'text') {
            if (message.role === 'user') return <p className="kw-literal" key={index}>{block.text}</p>
            return <div className="kw-answer-body" key={index}>
              <MarkdownContent sourcesOnly={!baseId || !!block.search_info || message.blocks.some(b => b.type === 'web_citation' || b.type === 'academic_citation')}
                className={index === 0 && block.text.startsWith('核心结论：') ? 'kw-core-conclusion' : undefined}>{block.text}</MarkdownContent>
              {block.search_info?.notices.filter(n => !block.text.includes(n)).map(n => <small key={n} className="kw-search-note">{n}</small>)}
              {block.search_info && Object.keys(block.search_info.queries).length > 0 && <details className="kw-search-terms">
                <summary>查看检索词</summary>
                {Object.entries(block.search_info.queries).map(([k, v]) => <div key={k}><b>{k === 'academic' ? 'OpenAlex' : '智谱'}</b> {v}</div>)}
              </details>}
            </div>
          }
          return <button className="kw-citation" key={index}
            onClick={() => onSource({ conversationId: conversation.id, messageId: message.id, citation: block })}>
            <span>[{block.source_id}]</span>
            <span>{(block.available === false ? undefined : documentTitles?.get(block.document_id)) ?? (block.title || block.filename)}
              <small>{uniqueCitationPages(block.locations).map(location => `第 ${location.page_label || location.page_index + 1} 页`).join('、') || '文字来源'} · 知识库文献 · 查看原文证据</small>
            </span>
          </button>
        })}
        {messageFormulas(message).map(([key, { formula, citation, number }]) => <section key={key} className="kw-original-formula" aria-label={`原文公式 (${number})`}>
        <p className={formula.status === 'locally_reviewed' ? 'kw-hint' : 'kw-warning'}>原文公式 ({number}) · {formula.status === 'locally_reviewed' ? '已本地核对' : formula.model === 'local_pdf_text_v1' ? '本地提取，需核对原页' : '机器转录，需核对原页'}</p>
        <MarkdownContent>{`$$\n${formula.latex}\n$$`}</MarkdownContent>
        <Button size="small" type="link" onClick={() => onSource({ conversationId: conversation.id, messageId: message.id, citation, pageIndex: formula.page_index })}>[{citation.source_id}] · 第 {formula.page_index + 1} 页 · 核对原文</Button>
      </section>)}
      {message.role === 'assistant' && message.status === 'completed' && <ZoteroReportSave text={message.blocks.map(block => {
        if (block.type === 'text') return block.text
        if (block.type === 'web_citation' || block.type === 'academic_citation') return `[${block.source_id}] ${block.title} · ${block.url}`
        return `[${block.source_id}] ${block.title || block.filename} · ${uniqueCitationPages(block.locations).map(p => `第 ${p.page_label || p.page_index + 1} 页`).join('、')}`
      }).join('\n\n')} />}
      </article>)}
      {pendingQuestion && pendingQuestion.baseId === baseId && pendingQuestion.chatId === chatId && !conversation?.messages.some(message => message.role === 'user' && message.request_id === pendingQuestion.requestId) && <article className="kw-message kw-message-user" aria-label="你的问题"><p className="kw-literal">{pendingQuestion.text}</p>{busy && <small className="kw-hint">等待回答</small>}</article>}
      {!savedFailure && turnAlert}
      {!['zotero_tools', 'zotero_research', 'skill_status'].includes(retrievalMode ?? '') && conversationId && (modelRequestId || activeId) && <ModelStream
        key={`${conversationId}:${modelRequestId ?? activeId}:${streamAttempt}`}
        url={knowledgeConversationEventsUrl(conversationId)}
        sourcesOnly={!baseId || searching || ['joint_search','web_search','academic_search'].includes(retrievalMode ?? '')}
        requestId={modelRequestId}
        runId={modelRequestId ? undefined : activeId ?? undefined}
        active={busy || !!activeId}
      />}
    {retrievalMode === 'zotero_tools' && (busy || activeId) && <p role="status" className="kw-progress">正在读取 Zotero 目录结构…</p>}
    {retrievalMode === 'zotero_research' && retrieval && <>
      <p role="status" className={busy || activeId ? 'kw-progress' : 'kw-hint'}>{retrievalLabel(retrieval)}</p>
      {!busy && !activeId && retrieval.available !== false && <>
        {retrieval.zotero_research?.can_resume && <Button size="small" disabled={loading || skills.busy || !!skills.error || !canAnswer} onClick={() => void send('继续文献检索')}>继续文献检索</Button>}
        {conversationId && retrieval.run_id && retrieval.zotero_research && <ZoteroResearchResults key={retrieval.run_id} conversationId={conversationId} runId={retrieval.run_id} />}
      </>}
    </>}
    {['web_search', 'academic_search', 'joint_search'].includes(retrievalMode ?? '') && (busy || activeId) && <p role="status" className="kw-progress">{stage === 'generating' ? '正在核对来源并生成回答…' : retrievalMode === 'joint_search' ? '正在联合检索文献和外部资料…' : '正在联网搜索…'}</p>}
    {!['skill_status', 'zotero_tools', 'zotero_research', 'general', 'web_search', 'academic_search', 'joint_search'].includes(retrievalMode ?? '') && (busy || conversation?.active_run_id || retrieval) && <p role="status" className={busy || conversation?.active_run_id ? 'kw-progress' : 'kw-hint kw-retrieval-summary'}>{retrieval ? `${retrieval.mode === 'full_document' ? '' : busy || conversation?.active_run_id ? stage === 'generating' ? '正在生成回答，已检索' : '正在检索' : '本轮检索'}${retrievalLabel(retrieval)}` : '正在处理请求…'}</p>}
    {retrievalMode === 'lexical_degraded' && retrieval?.available !== false && !retrieval?.semantic_coverage &&
      <p className="kw-warning">语义索引暂不可用，本轮使用关键词检索</p>}
    </div>
    {scopeLabel && <div className="kw-context" aria-label="当前检索范围">{baseName && scopeLabel !== '普通对话' && <span>{baseName} ／ </span>}<strong>{scopeLabel}</strong></div>}
    <form className="kw-composer" ref={composer} onSubmit={event => { event.preventDefault(); void send() }}>
      <Input.TextArea aria-label="文献问题" placeholder="直接提问，或查询 Zotero 文献库…" autoFocus={!chatId} value={draft} maxLength={2000} autoSize={{ minRows: 2, maxRows: 10 }} onChange={event => edit(event.target.value)} onKeyDown={event => handleChatKeyDown(event, edit)} />
      <div className="kw-composer-actions">
        <Button size="small" type="text" aria-label="联网搜索" className="kw-search-toggle" aria-pressed={webSearch}
          disabled={!canSearch || loading || busy || !!conversation?.active_run_id} onClick={() => setSearchOn(value => !value)}
          title={canSearch ? '用当前问题前 70 字生成智谱检索词' : '需要个人对话和支持联网搜索的服务'}>
          <svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"><circle cx="12" cy="12" r="10"/><ellipse cx="12" cy="12" rx="4" ry="10"/><path d="M2 12h20"/></svg>
          联网搜索
        </Button>
        <Button size="small" type="text" aria-label="学术搜索" className="kw-search-toggle kw-paper-toggle" aria-pressed={academicSearch}
          disabled={!canAcademic || loading || busy || !!conversation?.active_run_id} onClick={() => setAcademicOn(value => !value)}
          title={canAcademic ? '用 OpenAlex 检索学术论文' : '需要个人对话和支持 OpenAlex 的服务'}>
          <svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"><path d="m2 9 10-5 10 5-10 5zM6 11v6q6 4 12 0v-6M22 9v7"/></svg>
          学术搜索
        </Button>
        <Button type="text" size="small" aria-label="Zotero 快捷查询" disabled={loading || busy || !!conversation?.active_run_id} onClick={() => { setSearchOn(false); setAcademicOn(false); edit('查看已连接 Zotero 文献库的目录结构') }}>Zotero</Button>
        <SkillSelector selection={skills} disabled={loading || busy || !!conversation?.active_run_id} />
        <Dropdown trigger={['click']} placement="topRight" menu={{ selectable: true, selectedKeys: [profile?.id ?? binding.model_profile_id], items: [...profiles.map(item => ({ key: item.id, label: `${item.name}${item.configured ? '' : '（未配置）'}`, disabled: !item.configured })), { type: 'divider' as const }, { key: '__test_connection', label: testing ? '正在测试连接…' : '测试连接', disabled: testing || !profile }], onClick: ({ key }) => { if (key === '__test_connection') void testModel(); else onModelChange(key) } }}>
          <Button className="kw-model-button" type="text" size="small" aria-label="回答模型" disabled={busy || loading}><span>{profile?.name || '模型不可用'}</span><span aria-hidden="true">⌄</span></Button>
        </Dropdown>
        <Dropdown trigger={['click']} placement="topRight" menu={{ selectable: true, selectedKeys: [analysisDepth], items: [{ key: 'quick', label: '快速' }, { key: 'deep', label: '深入' }], onClick: ({ key }) => { const value = key as 'quick' | 'deep'; setAnalysisDepth(value); writeDepth(draftKey.current, value) } }}>
          <Button className="kw-depth-button" type="text" size="small" aria-label="分析深度" disabled={busy || loading}>{analysisDepth === 'quick' ? '快速' : '深入'}<span aria-hidden="true">⌄</span></Button>
        </Dropdown>
        {busy || conversation?.active_run_id ? <Button className="kw-stop-button" danger aria-label="停止生成" onClick={() => void cancel()}><span aria-hidden="true">■</span></Button> : <Button className="kw-send-button" aria-label="发送" type="primary" htmlType="submit" disabled={skills.busy || !!skills.error || loading || !canAnswer || !draft.trim()}><svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 19V5m-6 6 6-6 6 6" /></svg></Button>}
      </div>
      {searching && <small className="kw-search-notice">仅用当前问题前 70 字生成检索词，发送给{[webSearch && '智谱', academicSearch && 'OpenAlex'].filter(Boolean).join('和')}。检索时不附带历史或文献。</small>}
    </form>
  </section>
}
