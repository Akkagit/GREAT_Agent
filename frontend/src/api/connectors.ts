import { browserConfig } from './client'
import type { KnowledgeAccepted } from './knowledge'
import type { Page, SelectedAttachment } from './tools'

export interface ConnectorDevice {
  device_id: string; name: string; status: 'active' | 'paused' | 'revoked'
  last_seen: number | null; online: boolean; platform: string; version: string
}
export interface ConnectorAuthorization {
  request_id: string; name: string; user_code?: string; expires_at: number; account_label?: string
  status: 'pending' | 'approved' | 'activated' | 'rejected' | 'expired'; device_id?: string
}
export interface ConnectorRequest {
  request_id: string; expires_at: number; status: string; launch_url?: string
  authorization_id?: string; device_id?: string
}
export interface ConnectorInstaller {
  available: boolean; version?: string; reason?: string
  trust_profile?: 'project-key' | 'authenticode'; authenticode_verified?: boolean
  sha256?: string; publisher_notice?: string
}
export interface ServiceProvider { provider_id: string; name: string; version: string; allowed_tools: string[] }
export interface ServiceScope { library_type: 'users' | 'groups'; library_id: string; collection_key: string }
export interface ConnectorService {
  id: string; device_id: string; provider_id: string; name: string; enabled: boolean; status: string
  legacy_connection_id: string; source_id: string; scope: ServiceScope; error_code?: string; health?: string
  checked_at?: string | number | null
}
export interface ConnectorJob { id?: string; job_id?: string; status?: string; state?: string; result?: unknown; error?: unknown }
export interface SourceImportOperation { operation_id: string; state: string; result: KnowledgeAccepted | null; error_code?: string }
export type SourcePage<T> = Page<T> & { total_known: boolean; server_id?: string; next_cursor?: string | null; next_start?: number | null; scanned_count: number }

export class ConnectorError extends Error {
  readonly code: string
  readonly status: number
  constructor(message: string, code: string, status: number) {
    super(message); this.name = 'ConnectorError'; this.code = code; this.status = status
  }
}
async function request<T>(path: string, method = 'GET', body?: unknown, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`${browserConfig.apiBaseUrl}${path}`, {
    method, signal, cache: 'no-store', credentials: 'same-origin',
    ...(body === undefined ? {} : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  })
  const value = await response.json().catch(() => null)
  if (!response.ok) {
    const error = value?.error ?? value?.detail
    throw new ConnectorError(typeof error === 'string' ? error : error?.message ?? `连接请求失败（${response.status}）。`, error?.code ?? 'request_failed', response.status)
  }
  return value as T
}
const id = encodeURIComponent
function pause(milliseconds: number, signal?: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    if (signal?.aborted) { reject(new DOMException('Aborted', 'AbortError')); return }
    const abort = () => { clearTimeout(timer); reject(new DOMException('Aborted', 'AbortError')) }
    const timer = setTimeout(() => { signal?.removeEventListener('abort', abort); resolve() }, milliseconds)
    signal?.addEventListener('abort', abort, { once: true })
  })
}
async function submit<T>(action: () => Promise<T>): Promise<T> {
  try { return await action() } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    if (error instanceof ConnectorError && error.status < 500) throw error
    await pause(300)
    return action() // Caller retains the same request ID and exact payload.
  }
}
async function sourcePage<T>(sourceId: string, operation: string, args: Record<string, string | number | undefined>, signal?: AbortSignal): Promise<SourcePage<T>> {
  const params = new URLSearchParams({ request_id: crypto.randomUUID() })
  Object.entries(args).forEach(([key, value]) => { if (value !== undefined) params.set(key, String(value)) })
  const job = await submit(() => request<ConnectorJob>(`/sources/${id(sourceId)}/${operation}?${params}`, 'GET', undefined, signal))
  const jobId = job.job_id || job.id
  if (!jobId) throw new Error('来源未返回任务编号。')
  let value = job
  try {
    while (!['succeeded', 'failed', 'expired', 'cancelled'].includes(value.state || '')) {
      await pause(300, signal)
      value = await request<ConnectorJob>(`/tool-jobs/${id(jobId)}`, 'GET', undefined, signal)
    }
    if (value.state !== 'succeeded') throw new Error('来源读取未完成，请检查助手状态后重试。')
    const page = value.result as SourcePage<T> & { total: number | null }
    if (!page || !Array.isArray(page.items)) throw new Error('来源返回了无效分页数据。')
    // Existing components retain numeric offsets; total_known controls the UI.
    return { ...page, total: page.total ?? page.start + page.scanned_count }
  } catch (error) {
    if (signal?.aborted) void request(`/tool-jobs/${id(jobId)}/cancel`, 'POST', {}).catch(() => {})
    throw error
  }
}
async function importPdf(sourceId: string, baseId: string, attachmentKey: string, parser: string,
  pins: Pick<SelectedAttachment, 'expected_version' | 'expected_server_id'> | undefined, shared: boolean,
  requestId: string = crypto.randomUUID(), onOperation?: (value: SourceImportOperation) => void): Promise<KnowledgeAccepted> {
  const payload = { base_id: baseId, attachment_key: attachmentKey, parser, ...pins, publish_to_shared_library: shared, request_id: requestId }
  let value = await submit(() => request<SourceImportOperation>(`/sources/${id(sourceId)}/imports`, 'POST', payload))
  const deadline = Date.now() + 16 * 60 * 1000
  if (!value.operation_id || !value.state) throw new Error('导入未返回有效任务编号。')
  onOperation?.(value)
  while (!['succeeded', 'failed', 'cancelled'].includes(value.state)) {
    if (Date.now() > deadline) throw new Error('导入状态等待超时；任务仍保留，请刷新查看。')
    await pause(500)
    value = await request<SourceImportOperation>(`/source-imports/${id(value.operation_id)}`)
    if (!value.operation_id || !value.state) throw new Error('导入状态无效，请刷新查看。')
    onOperation?.(value)
  }
  if (value.state !== 'succeeded' || !value.result) throw new Error(value.state === 'cancelled' ? '已取消导入。' : `导入未完成（${value.error_code || 'IMPORT_FAILED'}）。`)
  return value.result
}
export const connectorsApi = {
  account: (signal?: AbortSignal) => request<{ username: string }>('/auth/me', 'GET', undefined, signal),
  devices: (signal?: AbortSignal) => request<{ items: ConnectorDevice[] }>('/connectors/devices', 'GET', undefined, signal),
  deviceState: (deviceId: string, status: 'active' | 'paused', signal?: AbortSignal) => request<ConnectorDevice>(`/connectors/devices/${id(deviceId)}`, 'PATCH', { status }, signal),
  revoke: (deviceId: string, signal?: AbortSignal) => request(`/connectors/devices/${id(deviceId)}`, 'DELETE', undefined, signal),
  installer: (signal?: AbortSignal) => request<ConnectorInstaller>('/connectors/client/windows/status', 'GET', undefined, signal),
  installerUrl: `${browserConfig.apiBaseUrl}/connectors/client/windows`,
  launch: (signal?: AbortSignal) => request<ConnectorRequest>('/connectors/requests', 'POST', {}, signal),
  launchStatus: (requestId: string, signal?: AbortSignal) => request<ConnectorRequest>(`/connectors/requests/${id(requestId)}`, 'GET', undefined, signal),
  lookup: (userCode: string, signal?: AbortSignal) => request<ConnectorAuthorization>('/connectors/authorizations/lookup', 'POST', { user_code: userCode }, signal),
  authorization: (requestId: string, signal?: AbortSignal) => request<ConnectorAuthorization>(`/connectors/authorizations/${id(requestId)}`, 'GET', undefined, signal),
  decide: (requestId: string, decision: 'approve' | 'reject', signal?: AbortSignal) => request<ConnectorAuthorization>(`/connectors/authorizations/${id(requestId)}/${decision}`, 'POST', {}, signal),
  catalog: (signal?: AbortSignal) => request<{ items: ServiceProvider[] }>('/service-catalog', 'GET', undefined, signal),
  services: (signal?: AbortSignal) => request<{ items: ConnectorService[] }>('/service-instances', 'GET', undefined, signal),
  addService: (input: { device_id: string; provider_id: string; name: string; scope: ServiceScope; request_id: string }, signal?: AbortSignal) => request<ConnectorService>('/service-instances', 'POST', input, signal),
  serviceState: (serviceId: string, enabled: boolean, signal?: AbortSignal) => request<ConnectorService>(`/service-instances/${id(serviceId)}`, 'PATCH', { enabled }, signal),
  test: (serviceId: string, requestId: string, signal?: AbortSignal) => request<ConnectorJob>(`/service-instances/${id(serviceId)}/test`, 'POST', { request_id: requestId }, signal),
  job: (jobId: string, signal?: AbortSignal) => request<ConnectorJob>(`/tool-jobs/${id(jobId)}`, 'GET', undefined, signal),
  browse: sourcePage,
  importPdf,
  cancelImport: (operationId: string) => request<SourceImportOperation>(`/source-imports/${id(operationId)}/cancel`, 'POST', {}),
}

// Only the opaque correlation ID enters the application protocol. Never accept a server URL or command from a response.
export function connectorLaunchUrl(requestId: string) {
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(requestId)) throw new Error('助手唤起请求无效，请重试。')
  return `great-assistant://connector/open?request_id=${encodeURIComponent(requestId)}`
}

export function connectorLocationParams(location: Pick<Location, 'search' | 'hash'> = window.location) {
  const params = new URLSearchParams(location.search)
  const fragment = new URLSearchParams(location.hash.replace(/^#\??/, ''))
  for (const key of ['connector_code', 'connector_request', 'connector_authorization', 'authorization_id']) {
    const value = fragment.get(key)
    if (value) params.set(key, value)
  }
  return params
}
