import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { clearPrivateDrafts, installAuthClient } from '../authClient'

class TestChannel extends EventTarget {
  static instances: TestChannel[] = []
  name: string
  close = vi.fn()
  constructor(name: string) { super(); this.name = name; TestChannel.instances.push(this) }
  receive(data: unknown) { this.dispatchEvent(new MessageEvent('message', { data })) }
}

describe('browser authentication lifecycle', () => {
  const navigate = vi.fn(), reload = vi.fn()
  let cleanup: (() => void) | undefined
  let nativeFetch: ReturnType<typeof vi.fn<typeof fetch>>

  beforeEach(() => {
    window.history.replaceState({}, '', '/')
    sessionStorage.clear(); localStorage.clear(); vi.clearAllMocks()
    TestChannel.instances = []
    nativeFetch = vi.fn<typeof fetch>().mockResolvedValue(new Response('{}', { status: 200 }))
    vi.stubGlobal('fetch', nativeFetch)
    vi.stubGlobal('BroadcastChannel', TestChannel)
    sessionStorage.setItem('great:library-creation:workspace:private', 'private file selections')
    sessionStorage.setItem('knowledge-draft:chat', 'private knowledge question')
    sessionStorage.setItem('great-agent-research-draft-v1:session', 'private research question')
    sessionStorage.setItem('great-agent-research-materials-v1:session', 'private materials')
    sessionStorage.setItem('great-skill-draft:knowledge:draft:new', '["my-method"]')
    sessionStorage.setItem('unrelated', 'keep')
    localStorage.setItem('great-agent-research-layout-v1', 'layout')
  })
  afterEach(() => { cleanup?.(); cleanup = undefined; vi.unstubAllGlobals(); window.history.replaceState({}, '', '/') })

  it('removes private drafts without removing unrelated storage or layout preferences', () => {
    clearPrivateDrafts()
    expect(Object.keys(sessionStorage)).toEqual(['unrelated'])
    expect(localStorage.getItem('great-agent-research-layout-v1')).toBe('layout')
  })

  it('returns an API 401 unchanged and redirects only once when the current-session probe also returns 401', async () => {
    const response = new Response('{}', { status: 401 })
    nativeFetch.mockResolvedValue(response)
    cleanup = installAuthClient({ navigate, reload })
    expect(await window.fetch('/api/v1/experiments')).toBe(response)
    await vi.waitFor(() => expect(navigate).toHaveBeenCalledExactlyOnceWith('/login'))
    expect(nativeFetch).toHaveBeenCalledWith('/api/v1/health', expect.objectContaining({ credentials: 'same-origin', cache: 'no-store' }))
    await window.fetch(new Request(new URL('/api/v1/health', location.href)))
    expect(navigate).toHaveBeenCalledExactlyOnceWith('/login')
    expect(sessionStorage.getItem('great:library-creation:workspace:private')).toBeNull()
    expect(sessionStorage.getItem('knowledge-draft:chat')).toBeNull()
    expect(sessionStorage.getItem('unrelated')).toBe('keep')
  })

  it('returns to a selected library on expiry without retaining an arbitrary destination', async () => {
    window.history.replaceState({}, '', '/?workspace=knowledge&knowledge_base=base-2&next=https://invalid.test/')
    nativeFetch.mockResolvedValue(new Response('{}', { status: 401 }))
    cleanup = installAuthClient({ navigate, reload })
    await window.fetch('/api/v1/health')
    await vi.waitFor(() => expect(navigate).toHaveBeenCalledExactlyOnceWith('/login?workspace=knowledge&knowledge_base=base-2'))
  })

  it('preserves only a valid connector continuation in the login fragment', async () => {
    window.history.replaceState({}, '', '/?next=https://untrusted.example/#connector_code=ABCD-EFGH&command=run')
    nativeFetch.mockResolvedValue(new Response('{}', { status: 401 }))
    cleanup = installAuthClient({ navigate, reload })
    await window.fetch('/api/v1/connectors/devices')
    await vi.waitFor(() => expect(navigate).toHaveBeenCalledExactlyOnceWith('/login#connector_code=ABCD-EFGH'))
  })

  it('preserves a newly authenticated tab when an older business request eventually returns 401', async () => {
    let releaseOldResponse!: (response: Response) => void
    const oldResponse = new Promise<Response>(resolve => { releaseOldResponse = resolve })
    nativeFetch.mockImplementationOnce(() => oldResponse)
    cleanup = installAuthClient({ navigate, reload })
    const pending = window.fetch('/api/v1/experiments')

    // Another tab has logged in while this earlier request was still outstanding.
    sessionStorage.setItem('knowledge-draft:chat', 'new-session private question')
    const expiredResponse = new Response('{}', { status: 401 })
    releaseOldResponse(expiredResponse)
    expect(await pending).toBe(expiredResponse)

    expect(navigate).not.toHaveBeenCalled()
    await vi.waitFor(() => expect(nativeFetch).toHaveBeenCalledWith('/api/v1/health', expect.objectContaining({ credentials: 'same-origin', cache: 'no-store' })))
    expect(sessionStorage.getItem('knowledge-draft:chat')).toBe('new-session private question')
    expect(sessionStorage.getItem('great-agent-research-draft-v1:session')).not.toBeNull()
  })

  it('does not erase drafts when the verification after an API 401 fails on the network', async () => {
    const response = new Response('{}', { status: 401 })
    nativeFetch.mockResolvedValueOnce(response).mockRejectedValueOnce(new TypeError('offline'))
    cleanup = installAuthClient({ navigate, reload })

    expect(await window.fetch('/api/v1/experiments')).toBe(response)
    expect(navigate).not.toHaveBeenCalled()
    await vi.waitFor(() => expect(nativeFetch).toHaveBeenCalledTimes(2))
    expect(sessionStorage.getItem('knowledge-draft:chat')).toBe('private knowledge question')
  })

  it('does not redirect for third-party failures or non-API requests', async () => {
    nativeFetch.mockResolvedValue(new Response('{}', { status: 401 }))
    cleanup = installAuthClient({ navigate, reload })
    await window.fetch('https://external.invalid/api/v1/private')
    await window.fetch('/assets/example.svg')
    expect(navigate).not.toHaveBeenCalled()
    expect(sessionStorage.getItem('knowledge-draft:chat')).not.toBeNull()
  })

  it('verifies a logout broadcast before redirecting and ignores a stale broadcast after another tab logs in', async () => {
    cleanup = installAuthClient({ navigate, reload })
    const channel = TestChannel.instances[0]
    expect(channel.name).toBe('great-auth')
    channel.receive('signed-out')
    await vi.waitFor(() => expect(nativeFetch).toHaveBeenCalledTimes(1))
    expect(nativeFetch).toHaveBeenCalledWith('/api/v1/health', expect.objectContaining({ credentials: 'same-origin', cache: 'no-store' }))
    expect(navigate).not.toHaveBeenCalled()
    expect(sessionStorage.getItem('knowledge-draft:chat')).not.toBeNull()
    nativeFetch.mockResolvedValue(new Response('{}', { status: 401 }))
    channel.receive('signed-out')
    await vi.waitFor(() => expect(navigate).toHaveBeenCalledWith('/login'))
    expect(sessionStorage.getItem('great:library-creation:workspace:private')).toBeNull()
    expect(sessionStorage.getItem('knowledge-draft:chat')).toBeNull()
  })

  it('keeps the page and its draft when a broadcast probe fails, and ignores unrelated messages', async () => {
    nativeFetch.mockRejectedValue(new TypeError('offline'))
    cleanup = installAuthClient({ navigate, reload })
    TestChannel.instances[0].receive('unrelated')
    expect(nativeFetch).not.toHaveBeenCalled()
    TestChannel.instances[0].receive('signed-out')
    await vi.waitFor(() => expect(nativeFetch).toHaveBeenCalledTimes(1))
    expect(navigate).not.toHaveBeenCalled()
    expect(sessionStorage.getItem('knowledge-draft:chat')).not.toBeNull()
  })

  it('reloads a restored browser-cache page and fully uninstalls handlers', () => {
    cleanup = installAuthClient({ navigate, reload })
    window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: false }))
    expect(reload).not.toHaveBeenCalled()
    window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))
    expect(reload).toHaveBeenCalledOnce()
    cleanup(); cleanup = undefined
    expect(window.fetch).toBe(nativeFetch)
    expect(TestChannel.instances[0].close).toHaveBeenCalledOnce()
    window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))
    expect(reload).toHaveBeenCalledOnce()
  })
})
