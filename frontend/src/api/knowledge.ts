import { ApiError, browserConfig } from './client'
import type { RenamedTitle } from './types'

export interface KnowledgeBase { source_type?: LibrarySource; publication_status?: 'draft' | 'published'; can_manage?: boolean; visibility?: 'shared' | 'private'; id: string; name: string; created_at: string }
export type LibrarySource = 'local_files' | 'zotero_snapshot'
export interface CreationItem { id: string; request_id: string; filename: string; status: 'ready' | 'failed'; error?: string }
export interface CreationSession { id: string; name?: string; source_type?: LibrarySource; visibility?: 'shared' | 'private'; status: 'open' | 'committed' | 'cancelled' | 'expired'; items: CreationItem[]; base_id?: string }
export type KnowledgeJobStatus = 'queued' | 'parsing' | 'indexing' | 'completed' | 'completed_with_warnings' | 'failed'
export interface KnowledgeJob {
  id: string
  document_id: string
  version_id: string | null
  status: KnowledgeJobStatus
  error_code?: string | null
  error_message?: string | null
  warnings?: string[]
}
export interface KnowledgeDocument {
  id: string
  base_id: string
  filename: string
  title?: string | null
  custom_title?: string | null
  display_metadata?: { title?: string | null }
  enabled: boolean
  active_version_id: string | null
  status: string
  latest_job?: KnowledgeJob | null
  page_count?: number
  chunk_count?: number
}

export function documentDisplayTitle(document: KnowledgeDocument, override?: string) {
  return override || document.custom_title || document.title || document.filename
}

export interface KnowledgeLocation { page_index: number; page_label: string; bbox?: number[] | null }
export interface KnowledgeChunk {
  id?: string
  chunk_id?: string
  document_id: string
  version_id: string
  title?: string
  text: string
  section?: string | null
  locations: KnowledgeLocation[]
  quality_flags: string[]
  score?: number
}
export interface KnowledgeAccepted { document: KnowledgeDocument; job: KnowledgeJob; duplicate: boolean }
export type KnowledgeParser = string
export interface KnowledgeParserDefinition {
  id: KnowledgeParser
  label: string
  available: boolean
  reason?: string
  skill_id?: string
  skill_version_id?: string
}

const root = `${browserConfig.apiBaseUrl}/knowledge`
const idPath = (id: string) => encodeURIComponent(id)

// File uploads use this client directly so their bytes never pass through the JSON client.
async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${root}${path}`, init)
  const body = await response.json().catch(() => null)
  if (!response.ok) {
    const error = body?.error ?? body?.detail
    const message = typeof error === 'string' ? error : error?.message
    throw new ApiError(message ?? `请求失败（${response.status}）`, error?.code ?? 'knowledge_request_failed', response.status)
  }
  return body as T
}
function jsonRequest(method: string, body: unknown, signal?: AbortSignal): RequestInit {
  return { method, body: JSON.stringify(body), headers: { 'Content-Type': 'application/json' }, signal }
}

export const knowledgeApi = {
  startCreation: (name: string, visibility: 'private' | 'shared', source_type: LibrarySource, request_id: string) =>
    request<CreationSession>('/creation-sessions', jsonRequest('POST', { name, visibility, source_type, request_id })),
  creation: (id: string) => request<CreationSession>(`/creation-sessions/${idPath(id)}`),
  stageFile: (id: string, requestId: string, file: File, signal?: AbortSignal) => request<CreationSession>(
    `/creation-sessions/${idPath(id)}/files?${new URLSearchParams({ filename: file.name, request_id: requestId })}`,
    { method: 'POST', body: file, signal, headers: { 'Content-Type': 'application/pdf' } }),
  removeItem: (id: string, item: string) => request<CreationSession>(`/creation-sessions/${idPath(id)}/items/${idPath(item)}`, { method: 'DELETE' }),
  cancelCreation: (id: string) => request<CreationSession>(`/creation-sessions/${idPath(id)}`, { method: 'DELETE' }),
  commitCreation: (id: string, request_id: string, ready_request_ids?: string[]) =>
    request<{ base: KnowledgeBase; items: KnowledgeAccepted[] }>(
      `/creation-sessions/${idPath(id)}/commit`,
      jsonRequest('POST', { request_id, ready_request_ids }),
    ),
  publish: (id: string, allow_partial: boolean) => request<KnowledgeBase>(`/bases/${idPath(id)}/publish`, jsonRequest('POST', { allow_partial })),
  listParsers: (signal?: AbortSignal) => request<{ items: KnowledgeParserDefinition[] }>('/parsers', { signal }),
  listBases: (signal?: AbortSignal) => request<{ items: KnowledgeBase[]; can_create_shared?: boolean }>('/bases', { signal }),
  createBase: (name: string, signal?: AbortSignal, visibility: 'shared' | 'private' = 'private') => request<KnowledgeBase>('/bases', jsonRequest('POST', { name, visibility }, signal)),
  listDocuments: (baseId: string, signal?: AbortSignal) => request<{ items: KnowledgeDocument[] }>(`/bases/${idPath(baseId)}/documents`, { signal }),
  upload: (baseId: string, file: File, signal?: AbortSignal) => {
    const extension = file.name.split('.').at(-1)?.toLowerCase()
    const mediaType = file.type || (extension === 'pdf' ? 'application/pdf' : extension === 'md' ? 'text/markdown' : 'text/plain')
    return request<KnowledgeAccepted>(`/bases/${idPath(baseId)}/documents?filename=${encodeURIComponent(file.name)}`, {
      method: 'POST', body: file, headers: { 'Content-Type': mediaType }, signal,
    })
  },
  getDocument: (id: string, signal?: AbortSignal) => request<KnowledgeDocument>(`/documents/${idPath(id)}`, { signal }),
  renameDocument: (id: string, title: string) =>
    request<RenamedTitle>(`/documents/${idPath(id)}/title`, jsonRequest('PATCH', { title })),
  setEnabled: (id: string, enabled: boolean, signal?: AbortSignal) => request<KnowledgeDocument>(`/documents/${idPath(id)}`, jsonRequest('PATCH', { enabled }, signal)),
  reparse: (id: string, parser: KnowledgeParser, requestId: string, signal?: AbortSignal) => request<KnowledgeAccepted>(`/documents/${idPath(id)}/reparse`, jsonRequest('POST', { parser, request_id: requestId }, signal)),
  getJob: (id: string, signal?: AbortSignal) => request<KnowledgeJob>(`/jobs/${idPath(id)}`, { signal }),
  search: (baseId: string, query: string, signal?: AbortSignal) => request<{ mode: 'lexical'; items: KnowledgeChunk[] }>(`/bases/${idPath(baseId)}/search`, jsonRequest('POST', { query, limit: 8 }, signal)),
  listChunks: (id: string, versionId: string, offset: number, signal?: AbortSignal) => request<{ items: KnowledgeChunk[]; total: number }>(`/documents/${idPath(id)}/chunks?version_id=${idPath(versionId)}&offset=${offset}&limit=20`, { signal }),
  getChunk: (id: string, signal?: AbortSignal) => request<KnowledgeChunk>(`/chunks/${idPath(id)}`, { signal }),
  originalUrl: (id: string, pageIndex?: number) => `${root}/documents/${idPath(id)}/original${pageIndex === undefined ? '' : `#page=${pageIndex + 1}`}`,
}
