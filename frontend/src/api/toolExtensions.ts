import { browserConfig } from './client'
import type { KnowledgeAccepted } from './knowledge'
const root = `${browserConfig.apiBaseUrl}/tool-services`
async function request<T>(url: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await fetch(root + url, { method, cache: 'no-store', ...(body === undefined ? {} : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }) })
  const value = await response.json().catch(() => null)
  if (!response.ok) throw new Error(value?.error?.message ?? (typeof value?.detail === 'string' ? value.detail : `工具请求失败（${response.status}）`))
  return value as T
}
export interface MCPService { id: string; name: string; endpoint: string; allowed: string[]; enabled: boolean }
export interface MCPTool { name: string; description: string; inputSchema: Record<string, unknown> }
export interface SyncChange { attachment_key: string; title: string; status: string; old_version?: number; remote_version?: number; plan_id?: string; message?: string }
export const extensionsApi = {
  mcpList: () => request<{ items: MCPService[]; can_manage: boolean }>('/mcp'),
  mcpCreate: (value: { name: string; endpoint: string; token: string; allow_loopback: boolean; allowed: string[] }) => request('/mcp', 'POST', value),
  mcpUpdate: (id: string, allowed: string[], enabled: boolean) => request('/mcp/' + encodeURIComponent(id), 'PATCH', { allowed, enabled }),
  mcpRemove: (id: string) => request('/mcp/' + encodeURIComponent(id), 'DELETE'),
  mcpDiscover: (id: string) => request<{ items: MCPTool[]; allowed: string[] }>('/mcp/' + encodeURIComponent(id) + '/discover', 'POST'),
  mcpCall: (id: string, name: string, arguments_: Record<string, unknown>) => request<{ text: string; truncated: boolean; notice: string }>('/mcp/' + encodeURIComponent(id) + '/call', 'POST', { name, arguments: arguments_ }),
  syncCheck: (id: string, base_id: string, start: number) => request<{ items: SyncChange[]; total: number; start: number; limit: number; notice: string }>('/sync/' + encodeURIComponent(id) + '/check', 'POST', { base_id, start }),
  syncApply: (id: string, plan_id: string) => request<KnowledgeAccepted>('/sync/' + encodeURIComponent(id) + '/apply', 'POST', { plan_id, confirmed: true }),
}
