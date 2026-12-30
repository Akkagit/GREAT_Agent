import { useEffect, useState } from 'react'
import { Button, Modal, Popover } from 'antd'

/** Visibility is a convenience; the server enforces administrator permissions. */
export function AccountActions({onDashboard, onArchive}:{onDashboard?:(page:'usage'|'models')=>void; onArchive?:()=>void}) {
  const [administrator, setAdministrator] = useState(false)
  const [username, setUsername] = useState('')
  const [open, setOpen] = useState(false)
  const [tasks, setTasks] = useState<{ label: string; count: number }[]>([])
  const [details,setDetails] = useState(false)

  useEffect(() => {
    let active = true
    let controller: AbortController | undefined
    async function readIdentity() {
      if (controller || !active) return
      const request = new AbortController()
      controller = request
      const timeout = window.setTimeout(() => request.abort(), 10000)
      try {
        const response = await fetch('/api/v1/auth/me', {
          credentials: 'same-origin', cache: 'no-store', signal: request.signal,
        })
        if (!response.ok) {
          if (active && response.status === 401) {
            setTasks([])
            setAdministrator(false)
            setUsername('')
            setDetails(false)
          }
          return
        }
        const identity: unknown = await response.json()
        if (active && identity && typeof identity === 'object' &&
            'role' in identity &&
            'id' in identity && Number.isSafeInteger(identity.id) &&
            'username' in identity && typeof identity.username === 'string') {
          setUsername(identity.username)
          setAdministrator(identity.role === 'admin')
          const counts = 'handover' in identity && identity.handover && typeof identity.handover === 'object'
            ? identity.handover as Record<string, number> : {}
          const labels = {libraries:'与管理员确认知识库移交和接收人',devices:'在连接中心解除设备及服务授权',
            configs:'与管理员确认个人配置归档',jobs:'等待任务结束或在对应模块终止'}
          const pending = Object.entries(labels).filter(([key]) => Number.isSafeInteger(counts[key]) && counts[key] > 0)
            .map(([key, label]) => ({ label, count: counts[key] }))
          setTasks(pending)
          if (!pending.length) setDetails(false)
        }
      } catch { /* Local instances without web auth and network failures hide admin tools. */ }
      finally { window.clearTimeout(timeout); controller = undefined }
    }
    void readIdentity()
    const timer = window.setInterval(()=>{if (!document.hidden) void readIdentity()},60000)
    return () => {
      active = false
      controller?.abort()
      window.clearInterval(timer)
    }
  }, [])

  const pending = tasks.length>0 && <>
    <Button size="small" style={{color:'#945511',background:'#fff4e3'}} onClick={()=>setDetails(true)}>待交接 {tasks.reduce((total, task) => total + task.count, 0)}</Button>
    <Modal title="请完成账户交接" open={details} onCancel={()=>setDetails(false)} footer={
      <Button type="primary" onClick={()=>setDetails(false)}>知道了</Button>}>
      <p>账户仍可使用。请在停用前核对以下事项。</p>
      <ul>{tasks.map(task => <li key={task.label}>{task.label}（{task.count}）</li>)}</ul>
      <p>如需帮助请联系管理员，无需提供密码或短信验证码。</p>
    </Modal>
  </>
  const actions = <div className={onArchive ? 'web-account-menu' : 'application-account'} aria-label="账号操作">
    {onArchive && <Button type="link" onClick={() => { setOpen(false); onArchive() }}>历史实验归档</Button>}
    {administrator && <Button type="link" onClick={() => { setOpen(false); onDashboard?.('usage') }} href={onDashboard?undefined:'/?admin=usage'}>管理看板</Button>}
    {administrator && <Button type="link" onClick={() => { setOpen(false); onDashboard?.('models') }} href={onDashboard?undefined:'/?admin=models'}>云端模型管理</Button>}
    {administrator && <Button type="link" href="/admin/accounts">账号管理</Button>}
    <Button type="link" href="/account">账号设置</Button>
    <form method="post" action="/api/v1/auth/logout">
      <Button htmlType="submit">退出登录</Button>
    </form>
  </div>
  if (!onArchive) return <>{pending}{actions}</>
  return <>{pending}<Popover placement="bottomRight" trigger="click" title={username || 'GREAT 账号'}
    open={open} onOpenChange={setOpen} content={actions}>
    <button className="web-avatar" aria-label="账号菜单" aria-expanded={open}>
      {username.slice(0, 1).toUpperCase() || 'G'}
    </button>
  </Popover></>
}
