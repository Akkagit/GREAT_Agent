import { browserConfig } from './client'

export type ParameterValue = string | number | boolean
export interface SolverField {
  id: string; label: string; path: string; kind: string; choices: string[]
  minimum: number | null; maximum: number | null; group: string
}
export interface SolverFile { id: string; name: string; relative_path: string; size: number; sha256: string; storage_path: string }
export interface SolverInput { id: string; tag: string; role: string; label: string; requested: string; required: boolean }
export interface SolverDraftSummary { id: string; revision: number; variant: string; task: string; filename: string; created_at: string }
export interface SolverDraft extends SolverDraftSummary {
  source?: 'template' | 'xml'
  fields: SolverField[]; values: Record<string, ParameterValue>; original_values: Record<string, ParameterValue>
  changes: Record<string, ParameterValue>; bindings: Record<string, string | null>; excluded: string[]
  inputs: SolverInput[]; unknown_inputs: string[]; outputs: string[]; inherited_note: string; files: SolverFile[]
  execution_supported: boolean
}
export interface SolverCatalog {
  programs: Array<{ id: string; label: string; description: string }>
  variants: Array<{ id: string; program: string; label: string; tasks: string[] }>
  execution_supported: boolean; capability_note: string
  limits: { max_file_bytes: number; max_files: number; max_total_bytes: number }
}
export interface SolverProposal { id: string; base_revision: number; changes: Record<string, ParameterValue>; diff: Array<{ field: string; label: string; before: ParameterValue; after: ParameterValue }> }
export interface SolverCheck { revision: number; ready: boolean; issues: string[]; xml: string | null; sha256: string | null; note: string }

const root = `${browserConfig.apiBaseUrl}/solver-configurations`
async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(root + path, { cache: 'no-store', ...init })
  const body = await response.json()
  if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : body.error?.message ?? '配置请求失败，请重试。')
  return body as T
}
function json(method: string, body: unknown, signal?: AbortSignal): RequestInit {
  return { method, signal, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }
}
export const solverConfigurations = {
  catalog: (signal?: AbortSignal) => request<SolverCatalog>('/catalog', { signal }),
  list: (signal?: AbortSignal) => request<{ items: SolverDraftSummary[] }>('', { signal }),
  get: (id: string, signal?: AbortSignal) => request<SolverDraft>(`/${id}`, { signal }),
  create: (body: { variant: string; task: string; template?: boolean; xml?: string; filename?: string }, signal?: AbortSignal) => request<SolverDraft>('', json('POST', body, signal)),
  bind: (draft: SolverDraft, bindings: Record<string, string | null>, excluded?: string[], signal?: AbortSignal) => request<SolverDraft>(`/${draft.id}/bindings`, json('PATCH', { expected_revision: draft.revision, bindings, ...(excluded === undefined ? {} : { excluded }) }, signal)),
  replaceFiles: (draft: SolverDraft, tag: string, ids: string[], signal?: AbortSignal) => request<SolverDraft>(`/${draft.id}/bindings`, json('PATCH', { expected_revision: draft.revision, role_files: { [tag]: ids } }, signal)),
  propose: (draft: SolverDraft, body: { message?: string; changes?: Record<string, ParameterValue> }, signal?: AbortSignal) => request<SolverProposal>(`/${draft.id}/proposals`, json('POST', { expected_revision: draft.revision, ...body }, signal)),
  accept: (id: string, proposalId: string, signal?: AbortSignal) => request<SolverDraft>(`/${id}/proposals/${proposalId}/accept`, json('POST', {}, signal)),
  check: (draft: SolverDraft, signal?: AbortSignal) => request<SolverCheck>(`/${draft.id}/check`, json('POST', { expected_revision: draft.revision }, signal)),
  upload: (id: string, file: File, signal?: AbortSignal) => request<SolverFile>(`/${id}/files?${new URLSearchParams({ name: file.webkitRelativePath || file.name, size: String(file.size) })}`, { method: 'POST', body: file, signal, headers: { 'Content-Type': 'application/octet-stream' } }),
  original: async (id: string, signal?: AbortSignal) => {
    const response = await fetch(`${root}/${id}/original`, { signal, cache: 'no-store' })
    if (!response.ok) throw new Error('无法读取原始 XML。')
    return response.text()
  },
  bundleUrl: (draft: SolverDraft) => `${root}/${draft.id}/bundle?revision=${draft.revision}`,
}

/** Prefer exact relative paths. Never pick the first of ambiguous basenames. */
export function matchSolverInputs(draft: SolverDraft): Record<string, string> {
  const normalize = (text: string) => text.replaceAll('\\', '/').toLowerCase()
  const bindings: Record<string, string> = {}
  for (const input of draft.inputs) {
    if (draft.bindings[input.id] || draft.excluded.includes(input.tag) || !input.requested) continue
    const path = normalize(input.requested), name = path.split('/').at(-1)
    const exact = draft.files.filter(file => normalize(file.relative_path) === path)
    const candidates = exact.length ? exact : draft.files.filter(file => normalize(file.name) === name)
    if (candidates.length === 1) bindings[input.id] = candidates[0].id
  }
  return bindings
}
