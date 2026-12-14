export type SkillScope = 'conversation' | 'knowledge' | 'research'
export type SkillSource = 'github' | 'skillhub' | 'clawhub' | 'zip'
export interface Skill {
  id: string
  name: string
  description: string
  source: SkillSource
  reference: string
  origin_url: string
  version_id: string
  version: string
  sha256: string
  enabled: boolean
  installed: boolean
  license?: string
  installed_by: string
  compatibility: { mode: string; notes: string[] }
  files: { path: string; size: number; sha256: string }[]
}
export interface SearchHit {
  source: SkillSource; reference: string; name: string; description: string
  publisher: string; version: string; url: string
}
export interface SkillPreview {
  preview_id: string; candidates: { entry_path: string; name: string; description: string; existing_skill_id?: string; requires_admin?: boolean; installed?: boolean; license?: string; files?: Skill['files']; compatibility?: Skill['compatibility'] }[]
  source: SkillSource; version: string
}
const root = (import.meta.env.VITE_API_BASE_URL ?? '/api/v1') + '/skills'
const id = encodeURIComponent
async function request<T>(path: string, method = 'GET', payload?: unknown): Promise<T> {
  const multipart = payload instanceof FormData
  const response = await fetch(root + path, {
    method, ...(payload === undefined ? {} : multipart ? { body: payload } : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) }),
  })
  const value = await response.json().catch(() => null)
  if (!response.ok) throw new Error(value?.error?.message ?? value?.detail?.message ?? (typeof value?.detail === 'string' ? value.detail : `技能请求失败（${response.status}）`))
  return value as T
}
export const skillsApi = {
  list: () => request<{ items: Skill[]; can_manage: boolean }>(''),
  search: (source: SkillSource, q: string) => request<{ items: SearchHit[] }>(`/search?${new URLSearchParams({ source, q })}`),
  preview: (source: SkillSource, reference: string, version?: string) => request<SkillPreview>('/preview', 'POST', { source, reference, version }),
  upload: (file: File) => { const data = new FormData(); data.set('file', file); return request<SkillPreview>('/upload', 'POST', data) },
  install: (preview_id: string, entry_path: string, update_skill_id?: string) => request<Skill>('/install', 'POST', { preview_id, entry_path, update_skill_id }),
  detail: (skillId: string) => request<Skill>('/' + id(skillId)),
  setEnabled: (skillId: string, enabled: boolean) => request<Skill>('/' + id(skillId), 'PATCH', { enabled }),
  uninstall: (skillId: string) => request('/' + id(skillId), 'DELETE'),
  downloadUrl: (skill: Skill) => root + '/' + id(skill.id) + '/download?version_id=' + id(skill.version_id),
  selection: (scope: SkillScope, scopeId: string) => request<{ skill_ids: string[] }>(`/selection/${scope}/${id(scopeId)}`),
  saveSelection: (scope: SkillScope, scopeId: string, skill_ids: string[]) => request<{ skill_ids: string[] }>(`/selection/${scope}/${id(scopeId)}`, 'PUT', { skill_ids }),
}
export function skillError(error: unknown) { return error instanceof Error ? error.message : '技能请求失败，请重试。' }
