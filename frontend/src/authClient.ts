/** Coordinate expired sessions without persisting credentials in browser storage. */
export function clearPrivateDrafts() {
  try {
    Object.keys(sessionStorage)
      .filter(key => /^(great:library-creation:|knowledge-draft:|great-skill-draft:|great-agent-research-(draft|materials)-v1:)/.test(key))
      .forEach(key => sessionStorage.removeItem(key))
  } catch { /* Authentication still works when browser storage is unavailable. */ }
}

type AuthNavigation = {
  navigate?: (url: string) => void
  reload?: () => void
}

export function installAuthClient({
  navigate = url => window.location.replace(url),
  reload = () => window.location.reload(),
}: AuthNavigation = {}): () => void {
  const originalFetch = window.fetch
  let disposed = false, leaving = false, checking = false
  let pendingCheck: AbortController | undefined
  let channel: BroadcastChannel | undefined

  function leave() {
    if (disposed || leaving) return
    leaving = true
    clearPrivateDrafts()
    // Keep only a bounded connector correlation/short code in the fragment. It
    // never becomes a redirect destination or a server-visible query parameter.
    const continuation = new URLSearchParams()
    for (const params of [new URLSearchParams(window.location.search), new URLSearchParams(window.location.hash.replace(/^#\??/, ''))]) {
      for (const key of ['connector_code', 'connector_request', 'connector_authorization', 'authorization_id']) {
        const value = params.get(key)
        if (value && (key === 'connector_code' ? /^[A-Z0-9]{4}-?[A-Z0-9]{4}$/i.test(value) : /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value))) continuation.set(key, value)
      }
    }
    const current = new URLSearchParams(window.location.search)
    const route = new URLSearchParams()
    for (const key of ['workspace', 'research_session', 'knowledge_base', 'knowledge_chat', 'experiment', 'configuration', 'admin', 'request_id']) {
      const value = current.get(key)
      if (value && /^[a-zA-Z0-9_-]{1,128}$/.test(value)) route.set(key, value)
    }
    navigate('/login' + (route.size ? '?' + route : '') + (continuation.size ? '#' + continuation : ''))
  }

  function isOwnApi(input: RequestInfo | URL) {
    try {
      const value = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
      const url = new URL(value, window.location.href)
      return url.origin === window.location.origin && url.pathname.startsWith('/api/')
    } catch { return false }
  }

  const authenticatedFetch: typeof fetch = async (input, init) => {
    const response = await originalFetch.call(window, input, init)
    if (response.status === 401 && isOwnApi(input)) void verifySignedOut()
    return response
  }
  window.fetch = authenticatedFetch

  async function verifySignedOut() {
    if (disposed || checking || leaving) return
    checking = true
    const controller = new AbortController()
    pendingCheck = controller
    const timeout = window.setTimeout(() => controller.abort(), 10000)
    try {
      // Recheck current cookies after a delayed 401 or broadcast; bypass this wrapper.
      const response = await originalFetch.call(window, '/api/v1/health', {
        credentials: 'same-origin', cache: 'no-store', signal: controller.signal,
      })
      if (response.status === 401) leave()
    } catch { /* A network error must not erase an authenticated tab's draft. */ }
    finally {
      window.clearTimeout(timeout)
      pendingCheck = undefined
      checking = false
    }
  }

  try {
    channel = new BroadcastChannel('great-auth')
    channel.addEventListener('message', event => {
      if (event.data === 'signed-out') void verifySignedOut()
    })
  } catch { /* API 401 responses remain sufficient when BroadcastChannel is unavailable. */ }

  const onPageShow = (event: PageTransitionEvent) => { if (event.persisted) reload() }
  window.addEventListener('pageshow', onPageShow)

  return () => {
    if (disposed) return
    disposed = true
    pendingCheck?.abort()
    channel?.close()
    window.removeEventListener('pageshow', onPageShow)
    if (window.fetch === authenticatedFetch) window.fetch = originalFetch
  }
}
