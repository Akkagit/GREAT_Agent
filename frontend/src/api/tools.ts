import { browserConfig } from './client'
import type { CreationSession, KnowledgeAccepted } from './knowledge'

export interface ToolConnection {
  source_id?: string
  write_enabled?: boolean
  id: string; name: string; backend: 'local' | 'web' | 'bridge' | 'connector'; library_type: 'users' | 'groups'; library_id: string
  collection_key: string; roots: string[]; enabled: boolean; status: string; checked_at?: string; has_key: boolean
}
export interface ConnectionInput {
  name: string; backend: 'local' | 'web'; library_type: 'users' | 'groups'; library_id: string
  collection_key: string; roots: string[]; api_key: string
}
export interface ZoteroItem {
  publication_title?: string; parent_key?: string
  imported_attachment_keys?: string[]; version?: number; key: string; title: string; item_type: string; date: string; authors: string; doi: string
  tags: string[]; children: number; is_pdf: boolean; link_mode: string; filename: string
}
export interface Page<T> { items: T[]; total: number; start: number }
export interface ZoteroCollection { key: string; name: string; parent: string }
const root = `${browserConfig.apiBaseUrl}/tool-services`
const path = (connection: string) => '/zotero/connections/' + encodeURIComponent(connection)
async function request<T>(url: string, method = 'GET', body?: unknown, signal?: AbortSignal): Promise<T> {
  const response = await fetch(root + url, { method, signal, cache: 'no-store',
    ...(body === undefined ? {} : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }) })
  const value = await response.json().catch(() => null)
  if (!response.ok) throw new Error(value?.error?.message ?? (typeof value?.detail === 'string' ? value.detail : `工具请求失败（${response.status}）`))
  return value as T
}
// Legacy clients count raw child rows (including notes) in total, but filter their items.
export function nextAttachmentStart(page: Page<ZoteroItem> & { next_start?: number | null }, start: number) {
  if (page.next_start !== undefined) return page.next_start
  const rawCount = Number.isFinite(page.total) ? Math.min(25, page.total - start) : page.items.length
  return rawCount > 0 ? start + rawCount : null
}
export interface DiscoveryCursor { collection_index: number; start: number; expected_collection_key: string; expected_server_id?: string }
export interface SelectedAttachment { connection: string; attachment_key: string; expected_version?: number; expected_server_id?: string }
export const toolsApi = {
  writeAccess: (id: string, enabled: boolean) => request(path(id) + '/write-access', 'PATCH', { enabled }),
  notes: (id: string, item: string, start = 0) => request<ZoteroNotes>(path(id) + '/items/' + encodeURIComponent(item) + '/notes?start=' + start),
  exportUrl: (id: string, item: string, format: 'bibtex' | 'ris') => root + path(id) + '/items/' + encodeURIComponent(item) + '/export?format=' + format,
  publishNotes: (id: string, item: string, document_id: string, start: number, include_attachment_key = '', preview_sha256 = '') => request(path(id) + '/items/' + encodeURIComponent(item) + '/publish-notes', 'POST', { document_id, start, include_attachment_key, preview_sha256, publish_to_shared_library: true }),
  previewNote: (id: string, item: string, text: string) => request<NotePreview>(path(id) + '/items/' + encodeURIComponent(item) + '/note-previews', 'POST', { text }),
  confirmNote: (preview: string) => request<{ key: string; duplicate: boolean }>('/zotero/note-previews/' + encodeURIComponent(preview) + '/confirm', 'POST', { confirmed: true }),
  catalog: (signal?: AbortSignal) => request<{ items: { id: string; enabled: boolean; version: string }[]; can_manage: boolean }>('', 'GET', undefined, signal),
  serviceState: (enabled: boolean) => request('/zotero', 'PATCH', { enabled }),
  connections: (signal?: AbortSignal) => request<{ items: ToolConnection[]; can_manage_local: boolean }>('/zotero/connections', 'GET', undefined, signal),
  create: (input: ConnectionInput) => request<ToolConnection>('/zotero/connections', 'POST', input),
  enable: (id: string, enabled: boolean) => request<ToolConnection>(path(id), 'PATCH', { enabled }),
  remove: (id: string) => request(path(id), 'DELETE'),
  test: (id: string) => request<{ status: string }>(path(id) + '/test', 'POST'),
  collections: (id: string, start: number, signal?: AbortSignal) => request<Page<ZoteroCollection> & { total_known?: boolean; server_id?: string }>(path(id) + '/collections?start=' + start, 'GET', undefined, signal),
  items: (id: string, options: { q: string; tag: string; collection: string; start: number }, signal?: AbortSignal) => request<Page<ZoteroItem> & { server_id?: string; source_version?: string; total_known?: boolean; next_start?: number | null }>(path(id) + '/items?' + new URLSearchParams({ ...options, start: String(options.start) }), 'GET', undefined, signal),
  collectionItems: (id: string, collection: string, children: boolean, cursor: DiscoveryCursor | null, signal?: AbortSignal, baseId?: string, q = '') => {
    const params = new URLSearchParams({ collection, include_children: String(children) })
    if (baseId) params.set('base_id', baseId)
    if (q) params.set('q', q)
    for (const [key, value] of Object.entries(cursor ?? {})) if (value !== undefined) params.set(key, String(value))
    return request<Page<ZoteroItem> & { server_id?: string; source_version?: string; total_known?: boolean; coverage?: { hierarchy_truncated: boolean }; next_cursor: DiscoveryCursor | null }>(
      path(id) + '/collection-items?' + params, 'GET', undefined, signal)
  },
  stageAttachment: (session: string, request_id: string, { connection, ...attachment }: SelectedAttachment, signal?: AbortSignal) =>
    request<CreationSession>(path(connection) + '/creation-sessions/' + encodeURIComponent(session) + '/attachments', 'POST', { request_id, ...attachment }, signal),
  attachments: (id: string, item: string, start: number, signal?: AbortSignal) => request<Page<ZoteroItem> & { item: ZoteroItem; server_id?: string; next_start?: number | null }>(path(id) + '/items/' + encodeURIComponent(item) + '/attachments?start=' + start, 'GET', undefined, signal),
  importPdf: (id: string, base_id: string, attachment_key: string, parser: string, pins?: Pick<SelectedAttachment, 'expected_version' | 'expected_server_id'>) => request<KnowledgeAccepted>(path(id) + '/imports', 'POST', { base_id, attachment_key, parser, ...pins, publish_to_shared_library: true }),
}
export interface ZoteroNotes { preview_sha256: string; item: ZoteroItem; items: { key: string; kind: string; text: string; comment: string; page_label: string }[]; total: number; start: number; notice: string }
export interface NotePreview { id: string; title: string; text: string; library_type: string; library_id: string; expires_in: number }
export function toolError(error: unknown) { return error instanceof Error ? error.message : '工具服务请求失败。' }
