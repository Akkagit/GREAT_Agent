const storageKey = 'great-skills-invalidation'
const eventName = 'great-skills-changed'

// The notification carries no skill contents. Each tab reads its own authorized API.
export function notifySkillsChanged(scope = 'catalog') {
  try {
    localStorage.setItem(storageKey, scope)
    localStorage.removeItem(storageKey)
  } catch { /* Refocus refresh also works when storage is unavailable. */ }
  if (scope === 'catalog') window.dispatchEvent(new Event(eventName))
}

export function watchSkills(scope: string, refresh: () => void) {
  function storage(event: StorageEvent) {
    if (event.key === storageKey && (event.newValue === 'catalog' || event.newValue === scope)) refresh()
  }
  window.addEventListener('storage', storage)
  window.addEventListener(eventName, refresh)
  window.addEventListener('focus', refresh)
  return () => {
    window.removeEventListener('storage', storage)
    window.removeEventListener(eventName, refresh)
    window.removeEventListener('focus', refresh)
  }
}
