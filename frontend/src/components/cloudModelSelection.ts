import { useEffect } from 'react'

export function cloudModelSelection<T extends { id: string; configured: boolean }>(
  profiles: T[], id: string, enabled?: boolean,
) {
  // Keep the server-side default alias for legacy sessions. Only explicit IDs must be reselected.
  const selected = profiles.find(row => row.id === id) ?? (id === 'default' ? profiles.find(row => row.configured) : undefined)
  const warning = enabled === false ? '管理员已暂时停用全部云端模型服务。'
    : !profiles.some(row => row.configured) ? '当前模块暂无可用的云端模型，请联系管理员。'
    : !selected?.configured ? '原选模型已被暂停或删除，请重新选择可用模型。' : null
  return { selected, warning }
}

export function useCloudModelRefresh(refresh: () => void) {
  useEffect(() => {
    const visible = () => { if (!document.hidden) refresh() }
    const timer = window.setInterval(visible, 15000)
    window.addEventListener('cloud-models-changed', refresh)
    window.addEventListener('focus', visible)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('cloud-models-changed', refresh)
      window.removeEventListener('focus', visible)
    }
  }, [refresh])
}
