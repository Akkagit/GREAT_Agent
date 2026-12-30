export const moduleLabels = { conversation: '对话', knowledge: '知识库', research: '科研' }
export type Module = keyof typeof moduleLabels
export interface ModelDraft {
  id: string
  display_name: string
  provider: string
  base_url: string
  model_name: string
  api_key: string
  modules: Module[]
  response_format: 'json_schema' | 'json_object'
  thinking: 'enabled' | 'disabled' | null
  max_tokens: number
  connect_timeout_seconds: number
  read_timeout_seconds: number
  request_timeout_seconds: number
  enabled: boolean
  is_default: boolean
  sort_order: number
}
export interface Profile extends Omit<ModelDraft, 'api_key'> {
  has_api_key: boolean
  api_key_tail: string
  last_test_status: 'unchecked' | 'ok' | 'failed'
  last_test_message: string
  last_test_at: string | null
  version: number
}
export interface Audit {
  id: string
  action: string
  actor: string
  profile_id: string | null
  created_at: string
  summary_json: string
}
export interface Overview {
  service: { enabled: boolean; version: number }
  items: Profile[]
  audit_recent: Audit[]
}
export type Probe = { ok: boolean; message: string; latency_ms: number }

async function request<T>(path = '', method = 'GET', body?: unknown): Promise<T> {
  const response = await fetch('/api/v1/admin/models' + path, {
    method, credentials: 'same-origin', cache: 'no-store', redirect: 'error',
    ...(body === undefined ? {} : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  })
  const data = await response.json().catch(() => null)
  if (response.status === 401) throw new Error('管理员当前密码不正确。')
  if (response.status === 403) throw new Error('仅管理员可管理云端模型。')
  if (!response.ok || !data) throw new Error(data?.error?.message ||
    (response.status === 409 ? '配置已更新，请刷新后重试。' : '模型请求失败，请稍后重试。'))
  return data as T
}

export const adminModels = {
  list: () => request<Overview>(),
  write: (path: string, method: 'POST' | 'PATCH', body: object) => request(path, method, body),
  test: (id: string) => request<Probe>('/' + encodeURIComponent(id) + '/test', 'POST'),
  draft: (draft: ModelDraft, profile_id?: string) => {
    const { model_name, base_url, api_key, response_format, thinking } = draft
    return request<Probe>('/test-draft', 'POST', { model_name, base_url, api_key, profile_id, response_format, thinking })
  },
}
