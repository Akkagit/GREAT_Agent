import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Drawer, Input, Popconfirm, Radio, Select, Tag } from 'antd'
import { skillsApi, skillError, type Skill, type SearchHit, type SkillPreview, type SkillSource } from '../api/skills'
import { notifySkillsChanged, watchSkills } from './skillChanges'
import './SharedSkills.css'
import { ToolServicesHome } from './ToolServicesHome'
import { clearConnectionLink } from './connectionLink'
import { SkillIcon } from './SkillIcon'

const sources = { github: 'GitHub', skillhub: '腾讯 SkillHub', clawhub: 'ClawHub', zip: '本地 ZIP' }
function sourceName(source: SkillSource) { return sources[source] ?? source }
function isReference(source: SkillSource, value: string) {
  return source === 'github' || /^https:\/\//i.test(value) || /^@?[^\s/]+\/[^\s/]+$/.test(value)
}

const views = [['installed', '已安装'], ['discover', '发现技能'], ['connections', '连接中心']] as const
type View = typeof views[number][0]

interface SkillsManagerProps { initialConnections?: boolean; onClose?: () => void; label?: string }

export function SkillsManager({ initialConnections = false, onClose, label = '技能管理' }: SkillsManagerProps) {
  const [start, setStart] = useState<View | null>(initialConnections ? 'connections' : null)

  function close() {
    clearConnectionLink()
    setStart(null)
    onClose?.()
  }
  return <>
    <Button className="skills-launch" type="text" aria-label={label} icon={<SkillIcon name="skills" />}
      aria-expanded={!!start} aria-haspopup="dialog" onClick={() => start ? close() : setStart('installed')}>{label}</Button>
    <Drawer rootClassName="great-skills-drawer" open={!!start} title="技能管理"
      closable={{ placement: 'end' }} size="min(100vw, clamp(740px, 56vw, 880px))" onClose={close} destroyOnHidden>
      {start && <Catalog initialTab={start} />}
    </Drawer>
  </>
}
function Catalog({ initialTab }: { initialTab: View }) {
  const [tab, setTab] = useState<View>(initialTab)
  const connecting = tab === 'connections'
  const [items, setItems] = useState<Skill[]>([]), [admin, setAdmin] = useState(false)
  const [source, setSource] = useState<SkillSource>('github'), [query, setQuery] = useState('')
  const [hits, setHits] = useState<SearchHit[] | null>(null), [preview, setPreview] = useState<SkillPreview | null>(null)
  const [detail, setDetail] = useState<Skill | null>(null), [updating, setUpdating] = useState<Skill | null>(null)
  const [entry, setEntry] = useState(''), [error, setError] = useState(''), [busy, setBusy] = useState(false)
  const [ready, setReady] = useState(false), lock = useRef(false), catalogTicket = useRef(0)
  async function refresh() {
    const ticket = ++catalogTicket.current
    const value = await skillsApi.list()
    if (ticket !== catalogTicket.current) return
    setItems(value.items); setAdmin(value.can_manage); setReady(true)
  }
  useEffect(() => {
    if (connecting) return
    let active = true
    const ticket = ++catalogTicket.current
    skillsApi.list().then(value => { if (active && ticket === catalogTicket.current) { setItems(value.items); setAdmin(value.can_manage); setReady(true) } })
      .catch(e => { if (active && ticket === catalogTicket.current) setError(skillError(e)) })
    const stop = watchSkills('catalog', () => { void refresh().catch(e => { if (active) setError(skillError(e)) }) })
    return () => { active = false; stop() }
  }, [connecting])
  async function run(action: () => Promise<void>) {
    if (lock.current) return
    lock.current = true; setBusy(true); setError('')
    try { await action() } catch (e) { setError(skillError(e)) }
    finally { lock.current = false; setBusy(false) }
  }
  function clear() { setHits(null); setPreview(null); setQuery(''); setEntry(''); setDetail(null); setUpdating(null); setError('') }
  function inspect(value: SkillPreview) {
    setPreview(value); setEntry(value.candidates.length === 1 ? value.candidates[0].entry_path : '')
  }
  const candidate = preview?.candidates.find(item => item.entry_path === entry)
  const needsAdmin = !!candidate?.requires_admin || candidate?.installed === false
  const restoring = candidate?.installed === false && !!candidate.existing_skill_id
  function discover() {
    void run(async () => {
      setPreview(null); setHits(null)
      if (isReference(source, query.trim())) inspect(await skillsApi.preview(source, query.trim()))
      else setHits((await skillsApi.search(source, query.trim())).items)
    })
  }
  function update(skill: Skill) {
    clear(); setTab('discover'); setUpdating(skill); setSource(skill.source)
    if (skill.source !== 'zip') void run(async () => inspect(await skillsApi.preview(skill.source, skill.reference)))
  }
  return <section className="skills-manager" aria-busy={busy}>
    <nav aria-label="技能管理视图">{views.map(([key, label]) =>
      <button key={key} type="button" disabled={busy} aria-pressed={tab === key} onClick={() => {
        if (tab === key) return
        if (connecting) clearConnectionLink()
        clear()
        setTab(key)
      }}><SkillIcon name={key} />{label}</button>)}</nav>
    {!connecting && error && <Alert type="error" role="alert" title={error} />}
    {connecting ? <ToolServicesHome /> : tab === 'installed' ? detail ? <>
      <Button size="small" disabled={busy} onClick={() => setDetail(null)}>返回列表</Button>
      <header><h2>{detail.name}</h2><p>{detail.description}</p></header>
      <dl className="skill-metadata">{[['来源', sourceName(detail.source)], ['发布标识', detail.reference], ['版本', detail.version], ['许可证', detail.license || '未声明'], ['安装者', detail.installed_by], ['内容摘要', detail.sha256]].map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
      <section><h3>能力与兼容性</h3><p>{detail.compatibility.mode === 'instructions_only' ? '技能说明与参考文本' : detail.compatibility.mode}</p>{detail.compatibility.notes.map(note => <p key={note}>{note}</p>)}</section>
      <details><summary>包内文件（{detail.files.length}）</summary><ul className="skill-files">{detail.files.map(file => <li key={file.path}><code>{file.path}</code><small>{file.size.toLocaleString()} B</small></li>)}</ul></details>
      <div className="skill-actions"><Button size="small" href={skillsApi.downloadUrl(detail)} download>导出 ZIP</Button>
        {admin && <><Button size="small" disabled={busy} onClick={() => update(detail)}>更新版本</Button>
          <Button size="small" disabled={busy} onClick={() => void run(async () => { const next = await skillsApi.setEnabled(detail.id, !detail.enabled); notifySkillsChanged(); setDetail(next); await refresh() })}>{detail.enabled ? '全局停用' : '全局启用'}</Button>
          <Popconfirm title="从共享库卸载此技能？" description="所有账号都将无法在后续对话中选用它。" okText="卸载" cancelText="取消" onConfirm={() => run(async () => { await skillsApi.uninstall(detail.id); notifySkillsChanged(); setDetail(null); await refresh() })}><Button size="small" danger disabled={busy}>卸载</Button></Popconfirm></>}
      </div></> : <>
      {!ready ? <Button size="small" disabled={busy} onClick={() => void run(refresh)}>{error ? '重试读取' : '读取共享库…'}</Button> : items.length ? items.map(item =>
        <button className="skill-row" key={item.id} type="button" disabled={busy} onClick={() => void run(async () => setDetail(await skillsApi.detail(item.id)))}>
          <span><strong>{item.name}</strong><small>{sourceName(item.source)} · {item.reference} · {item.version}</small><p>{item.description}</p></span>
          <Tag color={item.enabled ? 'green' : undefined}>{item.enabled ? '已启用' : '已停用'}</Tag>
        </button>) : <p className="skills-empty">尚未安装共享技能</p>}
    </> : <>
      {updating ? <h3>更新 {updating.name}</h3> : <label>技能来源<Select aria-label="技能来源" virtual={false} disabled={busy} value={source} onChange={next => { clear(); setSource(next) }} options={Object.entries(sources).map(([value, label]) => ({ value, label }))} /></label>}
      {source === 'zip' ? <label>上传技能包<input type="file" accept=".zip,application/zip" disabled={busy} onChange={event => {
        const file = event.target.files?.[0]; event.target.value = ''
        if (file) void run(async () => { setPreview(null); inspect(await skillsApi.upload(file)) })
      }} /></label> : updating ? <Button size="small" disabled={busy} onClick={() => void run(async () => inspect(await skillsApi.preview(source, updating.reference)))}>读取最新版本</Button> :
        <form className="skill-search" onSubmit={event => { event.preventDefault(); discover() }}>
          <Input aria-label={source === 'github' ? 'GitHub 仓库或子目录链接' : '技能搜索词'} placeholder={source === 'github' ? 'GitHub 仓库或子目录链接' : '名称、@发布者/技能名或链接'} value={query} disabled={busy} onChange={event => { setQuery(event.target.value); setHits(null); setPreview(null) }} />
          <Button htmlType="submit" autoInsertSpace={false} disabled={busy || !query.trim()}>{isReference(source, query.trim()) ? '解析链接' : '搜索'}</Button>
        </form>}
      {hits?.length === 0 && <p className="skills-empty">没有找到匹配的技能</p>}
      {hits?.map(hit => <button className="skill-row" key={hit.reference} type="button" disabled={busy} onClick={() => void run(async () => { setPreview(null); inspect(await skillsApi.preview(hit.source, hit.reference, hit.version || undefined)) })}>
        <span><strong>{hit.name}</strong><small>{hit.publisher} · {hit.version}</small><p>{hit.description}</p></span><span>预览</span></button>)}
      {preview && <section className="skill-preview"><h3>选择安装入口</h3><small>{sourceName(preview.source)}{preview.version && ' · ' + preview.version}</small>
        <Radio.Group value={entry} disabled={busy} onChange={event => setEntry(event.target.value)}>{preview.candidates.map(candidate =>
          <Radio value={candidate.entry_path} key={candidate.entry_path}><strong>{candidate.name}</strong><code>{candidate.entry_path}</code><p>{candidate.description}</p></Radio>)}</Radio.Group>
        {candidate && <section><p>许可证 · {candidate.license || '未声明'}</p>
          {candidate.compatibility?.notes.map(note => <p key={note}>{note}</p>)}
          {candidate.files && <details><summary>包内文件（{candidate.files.length}）</summary><ul className="skill-files">{candidate.files.map(file => <li key={file.path}><code>{file.path}</code><small>{file.size.toLocaleString()} B</small></li>)}</ul></details>}
        </section>}
        {needsAdmin && !admin && <p>此变更影响已有共享技能，请联系管理员。</p>}
        <Button type="primary" loading={busy} disabled={!entry || (needsAdmin && !admin)} onClick={() => void run(async () => {
          const skill = await skillsApi.install(preview.preview_id, entry, updating?.id ?? (needsAdmin ? candidate?.existing_skill_id : undefined))
          notifySkillsChanged(); setDetail(skill); setTab('installed'); setPreview(null); setUpdating(null); await refresh()
        })}>{restoring ? '重新安装' : updating || needsAdmin ? '确认更新' : '安装到共享库'}</Button>
      </section>}
    </>}
  </section>
}
