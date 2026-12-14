import { renderHook, act, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { useSkillSelection } from '../components/useSkillSelection'
import { skillsApi } from '../api/skills'

afterEach(() => { vi.restoreAllMocks(); sessionStorage.clear() })

describe('per-chat skills', () => {
  it('ignores a late history load after switching chats', async () => {
    let finish!: (value: { skill_ids: string[] }) => void
    vi.spyOn(skillsApi, 'selection').mockImplementation(async (_kind, id) => id === 'old' ? new Promise(done => { finish = done }) : { skill_ids: ['new-skill'] })
    const { result, rerender } = renderHook(({ id }) => useSkillSelection('knowledge', id), { initialProps: { id: 'old' } })
    rerender({ id: 'new' })
    await waitFor(() => expect(result.current.ids).toEqual(['new-skill']))
    await act(async () => finish({ skill_ids: ['old-skill'] }))
    expect(result.current.ids).toEqual(['new-skill'])
  })

  it('preserves the draft choices on the newly created chat if the separate preference save failed', async () => {
    vi.spyOn(skillsApi, 'saveSelection').mockRejectedValue(new Error('连接中断'))
    vi.spyOn(skillsApi, 'selection').mockResolvedValue({ skill_ids: [] })
    const { result, rerender } = renderHook(({ id }) => useSkillSelection('knowledge', id), { initialProps: { id: undefined as string | undefined } })
    await act(async () => result.current.change(['a', 'b']))
    await act(async () => result.current.bindCreated('created'))
    rerender({ id: 'created' })
    await waitFor(() => expect(result.current.ids).toEqual(['a', 'b']))
    expect(result.current.busy).toBe(false)
  })

  it('rejects a sixth skill and ignores a late preference write after navigating away', async () => {
    const original = ['a', 'b', 'c', 'd', 'e']
    vi.spyOn(skillsApi, 'selection').mockImplementation(async (_scope, id) => ({ skill_ids: id === 'first' ? original : ['other'] }))
    let finish!: (response: { skill_ids: string[] }) => void
    const save = vi.spyOn(skillsApi, 'saveSelection').mockImplementation(() => new Promise(resolve => { finish = resolve }))
    const { result, rerender } = renderHook(({ id }) => useSkillSelection('research', id), { initialProps: { id: 'first' } })
    await waitFor(() => expect(result.current.ids).toEqual(original))
    await act(async () => result.current.change([...original, 'f']))
    expect(save).not.toHaveBeenCalled()
    act(() => { void result.current.change(['a']) })
    rerender({ id: 'second' })
    await waitFor(() => expect(result.current.ids).toEqual(['other']))
    await act(async () => finish({ skill_ids: ['a'] }))
    expect(result.current.ids).toEqual(['other'])
  })

  it('reloads only the notified scope and waits for its outstanding PUT on refocus', async () => {
    const read = vi.spyOn(skillsApi, 'selection').mockResolvedValue({ skill_ids: ['a'] })
    let finish!: (response: { skill_ids: string[] }) => void
    vi.spyOn(skillsApi, 'saveSelection').mockImplementation(() => new Promise(resolve => { finish = resolve }))
    const { result } = renderHook(() => useSkillSelection('conversation', 'current'))
    await waitFor(() => expect(result.current.ids).toEqual(['a']))
    act(() => { window.dispatchEvent(new StorageEvent('storage', { key: 'great-skills-invalidation', newValue: 'conversation:other' })) })
    expect(read).toHaveBeenCalledTimes(1)
    act(() => { void result.current.change(['b']) })
    act(() => { window.dispatchEvent(new Event('focus')) })
    expect(read).toHaveBeenCalledTimes(1)
    read.mockResolvedValue({ skill_ids: ['b'] })
    await act(async () => finish({ skill_ids: ['b'] }))
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2))
    read.mockResolvedValue({ skill_ids: [] })
    act(() => { window.dispatchEvent(new StorageEvent('storage', { key: 'great-skills-invalidation', newValue: 'catalog' })) })
    await waitFor(() => expect(result.current.ids).toEqual([]))
  })

  it('restores a draft across remounts and starts another draft without its choices', async () => {
    const first = renderHook(() => useSkillSelection('research', undefined, 'unfinished'))
    await act(async () => first.result.current.change(['method']))
    first.unmount()
    const { result, rerender } = renderHook(({ draft }) => useSkillSelection('research', undefined, draft), { initialProps: { draft: 'unfinished' } })
    expect(result.current.ids).toEqual(['method'])
    rerender({ draft: 'another' })
    expect(result.current.ids).toEqual([])
  })

  it('keeps draft choices local and persists explicit removal on an existing chat', async () => {
    const save = vi.spyOn(skillsApi, 'saveSelection').mockResolvedValue({ skill_ids: [] })
    vi.spyOn(skillsApi, 'selection').mockResolvedValue({ skill_ids: ['s'] })
    const { result, rerender } = renderHook(({ id }) => useSkillSelection('research', id), { initialProps: { id: undefined as string | undefined } })
    await act(async () => result.current.change(['draft']))
    expect(result.current.ids).toEqual(['draft'])
    expect(save).not.toHaveBeenCalled()
    rerender({ id: 'saved' })
    await waitFor(() => expect(result.current.ids).toEqual(['s']))
    await act(async () => result.current.change([]))
    expect(save).toHaveBeenCalledWith('research', 'saved', [])
    expect(result.current.ids).toEqual([])
  })
})
