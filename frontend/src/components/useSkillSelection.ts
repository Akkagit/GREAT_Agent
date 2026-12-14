import { useCallback, useEffect, useRef, useState } from 'react'
import { notifySkillsChanged, watchSkills } from './skillChanges'
import { skillError, skillsApi, type SkillScope } from '../api/skills'

// Carry a newly created chat through a failed preference PUT. Its send still includes
// these IDs, and a failed send leaves the same choices editable on the new screen.
const pendingDrafts = new Map<string, string[]>()
const writes = new Map<string, Promise<unknown>>()
const draftPrefix = 'great-skill-draft:'
function readDraft(key: string): string[] {
  try {
    const value: unknown = JSON.parse(sessionStorage.getItem(draftPrefix + key) ?? '[]')
    return Array.isArray(value) && value.length <= 5 && value.every(id => typeof id === 'string') ? value : []
  } catch { return [] }
}
function storeDraft(key: string, ids: string[]) {
  try {
    if (ids.length) sessionStorage.setItem(draftPrefix + key, JSON.stringify(ids))
    else sessionStorage.removeItem(draftPrefix + key)
  } catch { /* The mounted draft remains available when storage is disabled. */ }
}
export function activeSkillDraft(workspace: 'knowledge' | 'research', create = false) {
  const key = draftPrefix + workspace + ':active'
  const fallback = create ? crypto.randomUUID() : 'new'
  try {
    if (create) sessionStorage.setItem(key, fallback)
    return sessionStorage.getItem(key) ?? fallback
  } catch { return fallback }
}
export function useSkillSelection(scope: SkillScope, id?: string, draft = 'new') {
  const key = id ? scope + ':' + id : scope + ':draft:' + draft
  const drafts = useRef(new Map<string, string[]>())
  const [revision, setRevision] = useState(0)
  const [state, setState] = useState({ key, ids: [] as string[], busy: !!id, error: '' })
  const owner = useRef<object | null>(null)
  const locked = useRef(false)
  const reload = useCallback(() => setRevision(value => value + 1), [])
  useEffect(() => {
    if (!id) return
    let active = true
    const stop = watchSkills(key, () => {
      const pending = writes.get(key)
      if (pending) void pending.catch(() => {}).then(() => { if (active) reload() })
      else reload()
    })
    return () => { active = false; stop() }
  }, [id, key, reload])
  useEffect(() => {
    const token = {}
    owner.current = token
    locked.current = false
    if (!id) setState({ key, ids: drafts.current.get(key) ?? (scope === 'conversation' ? [] : readDraft(key)), busy: false, error: '' })
    else {
      setState({ key, ids: [], busy: true, error: '' })
      const read = async () => {
        const pending = writes.get(key)
        if (pending) await pending.catch(() => {})
        const staged = pendingDrafts.get(key)
        if (staged) return { skill_ids: staged }
        return skillsApi.selection(scope, id)
      }
      read().then(value => {
        if (owner.current === token) {
          pendingDrafts.delete(key)
          setState({ key, ids: value.skill_ids, busy: false, error: '' })
        }
      }).catch(error => {
        if (owner.current === token) setState({ key, ids: [], busy: false, error: skillError(error) })
      })
    }
    return () => { owner.current = null }
  }, [scope, id, key, revision])
  async function change(ids: string[]) {
    if (state.key !== key || state.busy || locked.current || ids.length > 5) return
    if (!id) {
      drafts.current.set(key, ids)
      if (scope !== 'conversation') storeDraft(key, ids)
      setState({ key, ids, busy: false, error: '' })
      return
    }
    const token = owner.current
    locked.current = true
    setState(current => ({ ...current, busy: true, error: '' }))
    const request = skillsApi.saveSelection(scope, id, ids)
    writes.set(key, request)
    try {
      const value = await request
      notifySkillsChanged(key)
      pendingDrafts.delete(key)
      if (owner.current === token) setState({ key, ids: value.skill_ids, busy: false, error: '' })
    } catch (error) {
      if (owner.current === token) setState(current => ({ ...current, busy: false, error: skillError(error) }))
    } finally {
      if (writes.get(key) === request) writes.delete(key)
      if (owner.current === token) locked.current = false
    }
  }
  // Save a new draft's choices before navigation hands its freshly created ID to a new view.
  async function bindCreated(newId: string) {
    if (!state.ids.length) return
    try { await skillsApi.saveSelection(scope, newId, state.ids); notifySkillsChanged(scope + ':' + newId) }
    catch { pendingDrafts.set(scope + ':' + newId, state.ids) }
    drafts.current.delete(key)
    if (scope !== 'conversation') storeDraft(key, [])
  }
  return { ids: state.key === key ? state.ids : [], busy: state.key !== key || state.busy, error: state.key === key ? state.error : '', change, reload, bindCreated }
}
export type SkillSelection = ReturnType<typeof useSkillSelection>
