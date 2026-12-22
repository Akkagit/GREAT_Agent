import { connectorLocationParams } from '../api/connectors'

const connectionKeys = ['connector_code', 'connector_request', 'connector_authorization', 'authorization_id']

// 旧书签和助手回调只决定打开哪个抽屉，不参与工作区路由。
export function hasConnectionLink() {
  const params = connectorLocationParams()
  return params.get('workspace') === 'connectors' || connectionKeys.some(key => params.has(key))
}

export function clearConnectionLink() {
  const url = new URL(window.location.href)
  const hash = new URLSearchParams(url.hash.replace(/^#\??/, ''))
  if (url.searchParams.get('workspace') === 'connectors') {
    url.searchParams.delete('workspace')
    url.searchParams.delete('request_id')
  }
  // 保留原来的实验、知识库、科研会话及无关的锚点。
  for (const key of connectionKeys) {
    if (url.searchParams.has(key)) url.searchParams.delete(key)
    if (hash.has(key)) {
      hash.delete(key)
      url.hash = hash.toString()
    }
  }
  if (url.href !== window.location.href) window.history.replaceState(window.history.state, '', url)
}
