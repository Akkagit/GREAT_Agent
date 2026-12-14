import { MonitorHttpError, retryDelay, SseParser } from '../api/monitor'
import { knowledgeConversationEventsUrl } from '../api/knowledgeChat'
import type { KnowledgeRetrievalSummary, KnowledgeSemanticCoverage, ZoteroResearchSummary } from '../api/knowledgeChat'

export const terminalKnowledgeStages = new Set(['completed', 'failed', 'interrupted', 'cancelled', 'timed_out'])
const stages = new Set(['started', 'retrieving', 'generating', ...terminalKnowledgeStages])
const object = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value)
const count = (value: unknown): value is number => Number.isSafeInteger(value) && Number(value) >= 0

function publicZotero(value: unknown): ZoteroResearchSummary | undefined {
  if (!object(value) || !['discover', 'inventory'].includes(String(value.purpose))) return
  const counts = ['raw_records_seen', 'unique_papers', 'screened_papers', 'direct_count', 'related_count', 'uncertain_count', 'excluded_count', 'unresolved_duplicate_groups'] as const
  const flags = ['scan_complete', 'exact_count', 'can_resume', 'semantic', 'fulltext'] as const
  if (counts.some(key => !count(value[key])) || flags.some(key => typeof value[key] !== 'boolean')) return
  if (!Array.isArray(value.scope_names) || !Array.isArray(value.warnings) || [...value.scope_names, ...value.warnings].some(item => typeof item !== 'string')) return
  return {
    purpose: value.purpose as ZoteroResearchSummary['purpose'],
    ...Object.fromEntries(counts.map(key => [key, value[key]])) as Pick<ZoteroResearchSummary, typeof counts[number]>,
    ...Object.fromEntries(flags.map(key => [key, value[key]])) as Pick<ZoteroResearchSummary, typeof flags[number]>,
    scope_names: value.scope_names.slice(0, 10), warnings: value.warnings.slice(0, 20),
  }
}

function publicSemanticCoverage(value: unknown): KnowledgeSemanticCoverage | undefined {
  if (!object(value)) return
  const { document_count, ready_count, searched_count, pending_count, failed_count, reason } = value
  if (!count(document_count) || !count(ready_count) || !count(searched_count) || !count(pending_count) || !count(failed_count)) return
  if (searched_count > ready_count || ready_count + pending_count + failed_count > document_count) return
  const knownReason = typeof reason === 'string' && ['disabled', 'resources_unconfigured', 'index_building', 'index_failed', 'search_failed'].includes(reason)
  return { document_count, ready_count, searched_count, pending_count, failed_count,
    ...(knownReason ? { reason: reason as KnowledgeSemanticCoverage['reason'] } : {}) }
}

/** Only the server's public retrieval fields enter the reading surface. */
export function publicRetrieval(value: unknown, baseId: string): KnowledgeRetrievalSummary | undefined {
  if (!object(value) || (value.base_id === null ? '' : value.base_id) !== baseId || typeof value.base_name !== 'string' || !['selected', 'all_enabled'].includes(String(value.scope_mode)) || !count(value.document_count)) return
  const coverage = value.document_coverage
  const documentCoverage = object(coverage) && count(coverage.document_count) && count(coverage.page_count) && typeof coverage.complete === 'boolean'
    ? { document_count: coverage.document_count, page_count: coverage.page_count, complete: coverage.complete } : undefined
  const zotero = publicZotero(value.zotero_research)
  const semanticCoverage = publicSemanticCoverage(value.semantic_coverage)
  const channelHits = value.channel_hit_counts
  return {
    base_id: baseId, base_name: value.base_name, scope_mode: value.scope_mode as KnowledgeRetrievalSummary['scope_mode'], document_count: value.document_count,
    ...(typeof value.request_id === 'string' ? { request_id: value.request_id } : {}),
    ...(typeof value.run_id === 'string' ? { run_id: value.run_id } : {}),
    ...(value.available === false ? { available: false } : {
      ...(count(value.hit_count) ? { hit_count: value.hit_count } : {}),
      ...(count(value.evidence_count) ? { evidence_count: value.evidence_count } : {}),
      ...(typeof value.mode === 'string' ? { mode: value.mode } : {}),
      ...(['zotero_collections', 'zotero_planning', 'zotero_scan', 'zotero_screen', 'zotero_complete'].includes(String(value.action)) ? { action: value.action as KnowledgeRetrievalSummary['action'] } : {}),
      ...(documentCoverage ? { document_coverage: documentCoverage } : {}),
      ...(semanticCoverage ? { semantic_coverage: semanticCoverage } : {}),
      ...(object(channelHits) ? { channel_hit_counts: {
        ...(count(channelHits.lexical) ? { lexical: channelHits.lexical } : {}),
        ...(count(channelHits.dense) ? { dense: channelHits.dense } : {}),
        ...(count(channelHits.structure) ? { structure: channelHits.structure } : {}),
      } } : {}),
      ...(count(value.retrieval_rounds) ? { retrieval_rounds: value.retrieval_rounds } : {}),
      ...(count(value.max_retrieval_rounds) ? { max_retrieval_rounds: value.max_retrieval_rounds } : {}),
      ...(count(value.physical_model_requests) ? { physical_model_requests: value.physical_model_requests } : {}),
      ...(count(value.max_model_requests) ? { max_model_requests: value.max_model_requests } : {}),
      ...(typeof value.retrieval_stop_reason === 'string' ? { retrieval_stop_reason: value.retrieval_stop_reason } : {}),
      ...(zotero ? { zotero_research: zotero } : {}),
    }),
  }
}

interface Options {
  baseId: string; requestId?: string; runId?: string; signal: AbortSignal
  onProgress: (stage: string, retrieval?: KnowledgeRetrievalSummary) => void
  onDisconnect?: () => void
}

/** One active conversation stream. Replay catches short retrieval phases;
 * request/run identity excludes older turns. Terminal events end its lifetime. */
export function watchKnowledgeProgress(conversationId: string, options: Options) {
  let cursor = '0', failures = 0, stopped = false
  let controller: AbortController | undefined
  let reader: ReadableStreamDefaultReader<Uint8Array> | undefined
  let retryTimer: ReturnType<typeof setTimeout> | undefined
  const close = () => { stopped = true; controller?.abort(); void reader?.cancel().catch(() => {}); clearTimeout(retryTimer); options.signal.removeEventListener('abort', close) }
  options.signal.addEventListener('abort', close, { once: true })
  if (options.signal.aborted) { close(); return close }
  async function connect() {
    if (stopped) return
    controller = new AbortController()
    try {
      const response = await fetch(knowledgeConversationEventsUrl(conversationId), { signal: controller.signal, headers: { Accept: 'text/event-stream', 'Last-Event-ID': cursor } })
      if (stopped) return
      if (!response.ok) throw new MonitorHttpError(response)
      if (!response.body || !response.headers.get('Content-Type')?.includes('text/event-stream')) throw new Error('文献进度连接无效。')
      reader = response.body.getReader()
      const parser = new SseParser(message => {
        if (stopped || !/^\d+$/.test(message.id) || !stages.has(message.event)) return
        cursor = message.id
        const data: unknown = JSON.parse(message.data)
        if (!object(data) || (options.requestId ? data.request_id !== options.requestId : options.runId ? data.run_id !== options.runId : true)) return
        options.onProgress(message.event, publicRetrieval(data.retrieval, options.baseId))
        failures = 0
        if (terminalKnowledgeStages.has(message.event)) close()
      })
      while (!stopped) { const next = await reader.read(); if (next.done) { parser.finish(); break }; parser.push(next.value) }
      if (!stopped) throw new Error('文献进度连接中断。')
    } catch (error) {
      if (stopped) return
      controller?.abort(); await reader?.cancel().catch(() => {}); reader = undefined
      options.onDisconnect?.()
      // A scope/permission error cannot be repaired by reconnecting.
      if (error instanceof MonitorHttpError && error.status >= 400 && error.status < 500 && error.status !== 429) { close(); return }
      retryTimer = setTimeout(() => void connect(), retryDelay(failures++, Math.random, error instanceof MonitorHttpError ? error.retryAfterMs : undefined))
    }
  }
  void connect()
  return close
}

export function retrievalLabel(summary: KnowledgeRetrievalSummary) {
  const scope = summary.scope_mode === 'selected' ? `所选 ${summary.document_count} 篇` : `已启用 ${summary.document_count} 篇`
  if (summary.available === false) return `「${summary.base_name}」· ${scope} · 当前来源不可用`
  if (summary.mode === 'zotero_research') {
    const topic = summary.zotero_research
    if (!topic) return 'Zotero 文献检索 · 正在准备'
    return `${topic.scope_names.join('；') || 'Zotero 文献库'} · 已扫描 ${topic.raw_records_seen} 条 · 已核对 ${topic.screened_papers} 条 · 已确认 ${topic.direct_count} 篇 · 待核实 ${topic.uncertain_count} 条 · ${topic.exact_count ? '已完成盘点' : '部分结果'}`
  }
  if (summary.mode === 'full_document') {
    const coverage = summary.document_coverage
    return `全文阅读 · ${coverage?.document_count ?? summary.document_count}篇${coverage ? ` · 已读取${coverage.page_count}页文本${coverage.complete ? '' : ' · 存在文本缺口'}` : ''}`
  }
  const labels = [`「${summary.base_name}」· ${scope}`]
  const semantic = summary.semantic_coverage
  if (summary.mode === 'hybrid') {
    labels.push('混合检索')
    if (semantic) labels.push(`语义覆盖 ${semantic.searched_count}/${semantic.document_count}`)
  } else if (summary.mode === 'lexical_degraded' || (summary.mode === 'lexical' && semantic)) {
    labels.push('关键词检索')
  }
  if (semantic?.reason === 'index_building') labels.push('语义索引构建中')
  if (semantic?.reason === 'index_failed') labels.push(semantic.searched_count ? '部分语义索引未就绪' : '语义索引构建失败')
  if (semantic?.reason === 'resources_unconfigured') labels.push('语义资源未配置')
  if (semantic?.reason === 'search_failed') labels.push('语义检索暂不可用')
  if (summary.retrieval_rounds !== undefined) labels.push(`正文检索 ${summary.retrieval_rounds} 次`)
  if (summary.hit_count !== undefined) labels.push(`命中 ${summary.hit_count} 条`)
  if (summary.evidence_count !== undefined) labels.push(`证据 ${summary.evidence_count} 条`)
  if (summary.physical_model_requests !== undefined) labels.push(`模型请求 ${summary.physical_model_requests} 次`)
  return labels.join(' · ')
}
