import { useEffect, useState } from 'react'
import { Button } from 'antd'

/** Visibility is a convenience; the server enforces administrator permissions. */
export function AccountActions({onDashboard}:{onDashboard?:()=>void}) {
  const [administrator, setAdministrator] = useState(false)

  useEffect(() => {
    const controller = new AbortController()
    let active = true
    const timeout = window.setTimeout(() => controller.abort(), 10000)
    async function readIdentity() {
      try {
        const response = await fetch('/api/v1/auth/me', {
          credentials: 'same-origin', cache: 'no-store', signal: controller.signal,
        })
        if (!response.ok) return
        const identity: unknown = await response.json()
        if (active && identity && typeof identity === 'object' &&
            'role' in identity && identity.role === 'admin' &&
            'id' in identity && Number.isSafeInteger(identity.id) &&
            'username' in identity && typeof identity.username === 'string') {
          setAdministrator(true)
        }
      } catch { /* Local instances without web auth and network failures hide admin tools. */ }
      finally { window.clearTimeout(timeout) }
    }
    void readIdentity()
    return () => {
      active = false
      controller.abort()
      window.clearTimeout(timeout)
    }
  }, [])

  return <div className="application-account" aria-label="账号操作">
    {administrator && <Button type="link" onClick={onDashboard} href={onDashboard?undefined:'/?admin=usage'}>管理看板</Button>}
    {administrator && <Button type="link" href="/admin/accounts">账号管理</Button>}
    <Button type="link" href="/account">账号设置</Button>
    <form method="post" action="/api/v1/auth/logout">
      <Button htmlType="submit">退出登录</Button>
    </form>
  </div>
}
