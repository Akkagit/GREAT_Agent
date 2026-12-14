import { useEffect, useState } from 'react'
import { Button, Checkbox, Input, Popover, Tag } from 'antd'
import { skillsApi, skillError, type Skill } from '../api/skills'
import type { SkillSelection } from './useSkillSelection'
import { watchSkills } from './skillChanges'
import './SharedSkills.css'

export function SkillSelector({ selection, disabled = false }: { selection: SkillSelection; disabled?: boolean }) {
  const [open, setOpen] = useState(false), [query, setQuery] = useState('')
  const [items, setItems] = useState<Skill[]>([]), [error, setError] = useState(''), [loading, setLoading] = useState(false)
  const [generation, setGeneration] = useState(0)
  const selected = selection.ids
  const hasSelection = selected.length > 0
  useEffect(() => {
    const refresh = () => setGeneration(value => value + 1)
    return watchSkills('catalog', refresh)
  }, [])
  useEffect(() => {
    if (!open && !hasSelection) return
    let current = true
    // Report the lifecycle of the catalog request, including explicit retries.
    // oxlint-disable-next-line react/set-state-in-effect
    setLoading(true); setError('')
    skillsApi.list().then(result => { if (current) setItems(result.items) })
      .catch(error => { if (current) setError(skillError(error)) })
      .finally(() => { if (current) setLoading(false) })
    return () => { current = false }
  }, [open, hasSelection, generation])
  const filtered = items.filter(item => item.installed && item.enabled && (item.name + ' ' + item.source + ' ' + item.description).toLowerCase().includes(query.trim().toLowerCase()))
  const locked = disabled || selection.busy
  const list = <div className="skill-picker">
    <div className="skill-picker-title"><strong>对话技能</strong><span>{selected.length} / 5</span></div>
    <Input aria-label="搜索已安装技能" placeholder="搜索已安装技能" value={query} onChange={event => setQuery(event.target.value)} allowClear />
    {error ? <p role="alert">{error} <Button size="small" onClick={() => setGeneration(value => value + 1)}>重试</Button></p> :
      loading ? <p role="status">正在读取技能…</p> : filtered.length ? <div className="skill-picker-list">{filtered.map(item => {
        const checked = selected.includes(item.id)
        return <Checkbox key={item.id} checked={checked} disabled={locked || (!checked && selected.length >= 5)} onChange={() => void selection.change(checked ? selected.filter(id => id !== item.id) : [...selected, item.id])}>
          <strong>{item.name}</strong><small>{item.source} · {item.reference} · {item.version}</small>
        </Checkbox>
      })}</div> : <p>{query ? '没有匹配的技能' : '暂无已启用的技能'}</p>}
  </div>
  return <span className="skill-controls">
    <Popover trigger="click" placement="topLeft" open={open && !disabled} onOpenChange={setOpen} content={list}>
      <Button aria-label="选择技能" type="text" size="small" disabled={locked || !!selection.error}>技能 <span aria-hidden="true">⌄</span></Button>
    </Popover>
    {selected.map(id => <Tag key={id} closable={!locked} onClose={event => { event.preventDefault(); void selection.change(selected.filter(value => value !== id)) }}>{items.find(item => item.id === id)?.name ?? id}</Tag>)}
    {selection.error && <span role="alert" className="skill-error">{selection.error} <Button size="small" onClick={selection.reload}>重读技能</Button></span>}
  </span>
}
