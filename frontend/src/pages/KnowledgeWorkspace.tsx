import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Alert, Button, Checkbox, Input, Modal, Radio, Select } from 'antd'
import { documentDisplayTitle, knowledgeApi, type KnowledgeBase, type KnowledgeDocument } from '../api/knowledge'
import { knowledgeChatApi, type KnowledgeBinding, type KnowledgeConversation, type KnowledgeModelProfile, type KnowledgeSourceSelection } from '../api/knowledgeChat'
import { BaseWorkspace } from '../components/KnowledgeLibrary'
import { activeSkillDraft } from '../components/useSkillSelection'
import { useTitleEdits } from '../components/useTitleEdits'
import { useCloudModelRefresh } from '../components/cloudModelSelection'
import { KnowledgeChat } from '../components/KnowledgeChat'
import { KnowledgeSourcePanel } from '../components/KnowledgeSourcePanel'
import { LibraryCreate } from '../components/LibraryCreate'
import { KnowledgeLibrarySplit } from '../components/KnowledgeLibrarySplit'
import { FileDisplayTitle } from '../components/FileDisplayTitle'
import './KnowledgeWorkspace.css'

export interface KnowledgeWorkspaceProps {
  baseId?: string; chatId?: string; onLocationChange: (baseId?: string, chatId?: string) => void
  fileTitleEdits?: ReturnType<typeof useTitleEdits>
}
interface LibraryState { ids: string[]; scope: KnowledgeBinding['scope_mode']; model: string; draft: string; chatId?: string }
type LibrarySetup = { visibility: 'private' | 'shared'; name: string }
export function KnowledgeWorkspace({ baseId, chatId, onLocationChange, fileTitleEdits }: KnowledgeWorkspaceProps) {
  const [bases, setBases] = useState<KnowledgeBase[]>([])
  const [selected, setSelected] = useState(baseId ?? '')
  const [canShare, setCanShare] = useState(false)
  const [profiles, setProfiles] = useState<KnowledgeModelProfile[]>([])
  const [serviceEnabled, setServiceEnabled] = useState<boolean>()
  const refresh = useCallback(() => {
    knowledgeChatApi.models().then(result => {
      setProfiles(result.items); setServiceEnabled(result.service_enabled)
    }).catch(() => setError('模型列表读取失败，请刷新重试。'))
  }, [])
  useCloudModelRefresh(refresh)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const saved = useRef(new Map<string, LibraryState>())
  const route = useRef({ baseId, chatId }); route.current = { baseId, chatId }
  const [lastRouteBase, setLastRouteBase] = useState(baseId)
  if (baseId !== lastRouteBase) { setLastRouteBase(baseId); setSelected(baseId ?? '') }
  useEffect(() => {
    const controller = new AbortController()
    Promise.allSettled([knowledgeApi.listBases(controller.signal), knowledgeChatApi.models(controller.signal)]).then(([library, models]) => {
      if (controller.signal.aborted) return
      if (library.status === 'fulfilled') {
        const { items, can_create_shared } = library.value
        setBases(items); setCanShare(can_create_shared === true)
        if (route.current.baseId === undefined && !route.current.chatId && items.length) { setSelected(items[0].id); onLocationChange(items[0].id, undefined) }
      } else setError(String(library.reason))
      if (models.status === 'fulfilled') { setProfiles(models.value.items); setServiceEnabled(models.value.service_enabled) }
      else setError(String(models.reason))
      setLoading(false)
    })
    return () => controller.abort()
    // Initial discovery. Browser navigation is handled independently.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  function changeBase(id: string) { setSelected(id); onLocationChange(id, saved.current.get(id)?.chatId) }
  function updateBase(base: KnowledgeBase) { setBases(rows => [...rows.filter(row => row.id !== base.id), base]) }
  return <LibraryView key={selected} id={selected} chatId={chatId} bases={bases} profiles={profiles} serviceEnabled={serviceEnabled} canShare={canShare} loading={loading} initialError={error}
    initial={saved.current.get(selected)} remember={state => saved.current.set(selected, state)} changeBase={changeBase}
    onChat={id => onLocationChange(selected, id)} updateBase={updateBase} fileTitleEdits={fileTitleEdits} />
}

function LibraryView({ id, chatId, bases, profiles, serviceEnabled, canShare, loading, initialError, initial, remember, changeBase, onChat, updateBase, fileTitleEdits }: {
  id: string; chatId?: string; bases: KnowledgeBase[]; profiles: KnowledgeModelProfile[]; serviceEnabled?: boolean; canShare: boolean; loading: boolean; initialError: string
  initial?: LibraryState; remember: (state: LibraryState) => void; changeBase: (id: string) => void; onChat: (chat?: string) => void; updateBase: (base: KnowledgeBase) => void
  fileTitleEdits?: ReturnType<typeof useTitleEdits>
}) {
  const base = bases.find(row => row.id === id)
  const [documents, setDocuments] = useState<KnowledgeDocument[]>([])
  const [documentsLoaded, setDocumentsLoaded] = useState(false)
  const [rosterError, setRosterError] = useState('')
  const [rosterRevision, setRosterRevision] = useState(0)
  const [ids, setIds] = useState(initial?.ids ?? [])
  const [scope, setScope] = useState<KnowledgeBinding['scope_mode']>(initial?.scope ?? 'selected')
  const [model, setModel] = useState(initial?.model ?? 'default')
  const [draft, setDraft] = useState(() => initial?.draft ?? activeSkillDraft('knowledge'))
  const [view, setView] = useState<'chat' | 'parsing'>('chat')
  const [creating, setCreating] = useState<LibrarySetup | null>(null)
  const [creationChoice, setCreationChoice] = useState<LibrarySetup | null>(null)
  const [source, setSource] = useState<KnowledgeSourceSelection | null>(null)
  const [openedId, setOpenedId] = useState<string | null>(null)
  const opened = documents.find(row => row.id === openedId)
  const [conversations, setConversations] = useState<KnowledgeConversation[]>([])
  const { titles, rememberTitle } = useTitleEdits()
  const localFileTitles = useTitleEdits()
  const { titles: savedDocumentTitles, rememberTitle: rememberDocumentTitle } = fileTitleEdits ?? localFileTitles
  const documentTitles = useMemo(() => {
    const aliases = new Map<string, string>()
    for (const row of documents) {
      const title = savedDocumentTitles.get(row.id) ?? row.custom_title
      if (title) aliases.set(row.id, title)
    }
    return aliases
  }, [documents, savedDocumentTitles])
  const [query, setQuery] = useState('')
  const [error, setError] = useState('')
  const [mobile, setMobile] = useState('chat')
  const beforeCreate = useRef('chat')
  const [partial, setPartial] = useState(false)
  const [publishing, setPublishing] = useState(false)
  useEffect(() => { remember({ ids, scope, model, draft, chatId }) }, [ids, scope, model, draft, chatId, remember])
  useEffect(() => {
    const controller = new AbortController()
    knowledgeChatApi.list(id, controller.signal).then(value => {
      if (!controller.signal.aborted) setConversations(current => [...current, ...value.items.filter(row => !current.some(existing => existing.id === row.id))])
    }).catch(e => { if (!controller.signal.aborted) setError(String(e)) })
    return () => controller.abort()
  }, [id])
  const [lastChat, setLastChat] = useState(chatId)
  if (chatId !== lastChat) { setLastChat(chatId); setSource(null); setOpenedId(null); if (mobile === 'source') setMobile('chat') }
  const savedSelection = useRef(initial?.chatId && initial.chatId === chatId ? initial : null)
  const updateDocuments = useCallback((items: KnowledgeDocument[]) => { setDocuments(items); setDocumentsLoaded(true); setRosterError('') }, [])
  const restore = useCallback((binding: KnowledgeBinding) => { const saved = savedSelection.current
    savedSelection.current = null
    setIds(saved?.ids ?? binding.document_ids); setScope(saved?.scope ?? binding.scope_mode); setModel(saved?.model ?? binding.model_profile_id) }, [])
  const history = useCallback((chat: KnowledgeConversation) => setConversations(rows => [chat, ...rows.filter(row => row.id !== chat.id)]), [])
  function newConversation() { setDraft(activeSkillDraft('knowledge', true)); setSource(null); setOpenedId(null); setMobile('chat'); onChat(undefined) }
  function closeSource() { setSource(null); setOpenedId(null); setMobile('chat') }
  function continueCreation() {
    const name = creationChoice?.name.trim()
    if (!creationChoice || !name || (creationChoice.visibility === 'shared' && !canShare)) return
    beforeCreate.current = mobile
    setCreating({ ...creationChoice, name })
    setCreationChoice(null)
    setMobile('chat')
  }

  const showSource = !creating && view === 'chat' && Boolean(source || opened)
  const ready = documents.filter(row => row.enabled && row.active_version_id).map(row => row.id)
  const selected = scope === 'all_enabled' ? ready : ids.filter(key => ready.includes(key))
  const unavailable = documentsLoaded && scope === 'selected' ? ids.length - selected.length : 0
  // The server supplies the accessible roster. Zotero is a source label within each access group.
  const groups = [
    { label: '个人文献库', rows: bases.filter(row => row.visibility === 'private') },
    { label: '共享文献库', rows: bases.filter(row => row.visibility !== 'private') },
  ]
  const libraryOptions = groups.filter(group => group.rows.length).map(group => ({
    label: group.label, options: group.rows.map(row => ({
      value: row.id, label: row.name, sourceType: row.source_type,
    })),
  }))
  const libraryKind = base?.visibility === 'private' ? '个人' :
    base?.publication_status === 'draft' ? '共享草稿' : '共享'
  const keyword = query.trim().toLowerCase()
  const filtered = documents.filter(row =>
    [documentDisplayTitle(row, documentTitles.get(row.id)), row.title, row.filename]
      .some(label => label?.toLowerCase().includes(keyword)),
  )
  const partialNeeded = documents.some(row => row.enabled && !row.active_version_id && (row.latest_job?.status ?? row.status) === 'failed')
  async function publish() {
    if (!base || publishing) return
    setPublishing(true); setError('')
    try { updateBase(await knowledgeApi.publish(id, partialNeeded && partial)) } catch (e) { setError(String(e)) }
    finally { setPublishing(false) }
  }

  return <main className={'kw-page kw-mobile-' + mobile + (showSource ? ' kw-with-source' : '')} aria-label="文献知识库">
    <Modal title="新建文献库" centered width={424} open={creationChoice !== null} destroyOnHidden
      okText="继续" cancelText="取消" cancelButtonProps={{ autoInsertSpace: false }}
      onCancel={() => setCreationChoice(null)} onOk={continueCreation}
      okButtonProps={{ 'aria-label': '继续', autoInsertSpace: false,
        disabled: !creationChoice?.name.trim() || (creationChoice.visibility === 'shared' && !canShare) }}>
      {creationChoice && <>
        <Radio.Group className="kw-create-types" aria-label="文献库类型" value={creationChoice.visibility}
          onChange={event => setCreationChoice({ ...creationChoice, visibility: event.target.value })}>
          <Radio value="private" aria-label="个人"><strong>个人</strong><small>仅自己可见</small></Radio>
          <Radio value="shared" aria-label="共享" disabled={!canShare}>
            <strong>共享</strong><small>{canShare ? '发布后向有权限的账户开放' : '需要共享库创建权限'}</small>
          </Radio>
        </Radio.Group>
        <label className="kw-create-name">文献库名称
          <Input aria-label="文献库名称" value={creationChoice.name} placeholder="输入文献库名称" maxLength={200}
            onChange={event => setCreationChoice({ ...creationChoice, name: event.target.value })}
            onPressEnter={event => {
              if (!event.nativeEvent.isComposing && event.nativeEvent.keyCode !== 229) continueCreation()
            }} />
        </label>
      </>}
    </Modal>
    <nav className="kw-mobile-nav" aria-label="文献区域切换">{(showSource ? ['library', 'chat', 'source'] : ['library', 'chat']).map(pane => <Button key={pane} disabled={!!creating} aria-pressed={mobile === pane} onClick={() => setMobile(pane)}>{{library:'材料', chat:'对话', source:'证据'}[pane]}</Button>)}</nav>
    <aside className="kw-library" aria-label="文献范围">
      <header className="kw-library-heading">
        <h2>文献库</h2>
        <Button size="small" type="primary" aria-label="新建文献库" disabled={loading || !!creating}
          onClick={() => setCreationChoice({ visibility: 'private', name: '' })}>＋ 新建文献库</Button>
      </header>
      <div className="kw-library-picker">
        <Select<string> aria-label="当前知识库" value={base?.id} onChange={changeBase} virtual={false}
          disabled={!!creating} loading={loading} placeholder="选择文献库" options={libraryOptions}
          optionRender={option => <span className="kw-library-option">
            <span>{option.label}</span>
            {option.data.sourceType === 'zotero_snapshot' && <small className="kw-library-kind">Zotero</small>}
          </span>} />
        {base && <span className="kw-library-kind">{libraryKind}</span>}
      </div>
      <KnowledgeLibrarySplit
        history={<>
          <div className="kw-history-heading">
            <h3>对话历史</h3>
            {id && <button type="button" className="kw-library-link" disabled={!!creating}
              onClick={() => changeBase('')}>普通对话</button>}
          </div>
          <nav className="kw-history" aria-label="历史文献对话">
            {conversations.map(chat => <button type="button" key={chat.id} disabled={!!creating}
              aria-current={chat.id === chatId ? 'page' : undefined}
              onClick={() => { setView('chat'); setMobile('chat'); onChat(chat.id) }}>
              {(titles.get(chat.id) ?? chat.custom_title ?? chat.title) || '新对话'}
            </button>)}
          </nav>
          {!conversations.length && <p className="kw-library-empty">暂无对话</p>}
        </>}
        files={<>
          <div className="kw-files-heading">
            <h3>文件库 <small>{documents.length} 篇</small></h3>
            <button type="button" className="kw-library-link" disabled={!base || !!creating}
              onClick={() => { setView('parsing'); setMobile('chat') }}>管理文献</button>
          </div>
          <Input aria-label="筛选文献" disabled={!!creating || !base} value={query} placeholder="搜索当前库文献"
            onChange={event => setQuery(event.target.value)} />
          <div className="kw-scope">
            <span>检索范围</span>
            <div aria-label="检索范围">{(['selected', 'all_enabled'] as const).map(mode =>
              <button type="button" key={mode} disabled={!!creating || !id} aria-pressed={scope === mode}
                onClick={() => setScope(mode)}>{mode === 'selected' ? '所选 ' + ids.filter(key => ready.includes(key)).length : '全库'}</button>
            )}</div>
          </div>
          <div className="kw-doc-list">{filtered.map(row => {
            const title = documentDisplayTitle(row, documentTitles.get(row.id))
            const zoteroTitle = row.display_metadata?.title?.trim()
            return <article key={row.id} className={'kw-doc' + (selected.includes(row.id) ? ' is-selected' : '')}>
              <div className="kw-doc-heading">
                <Checkbox aria-label={'选择 ' + title} disabled={!!creating || !ready.includes(row.id)}
                  checked={selected.includes(row.id)} onChange={event => {
                    setIds(event.target.checked ? [...selected, row.id] : selected.filter(key => key !== row.id))
                    setScope('selected')
                  }} />
                <span className="kw-file-type" aria-hidden="true">{/\.pdf$/i.test(row.filename) ? 'PDF' : '文档'}</span>
                <FileDisplayTitle label="文献" title={title} disabled={!!creating}
                  originalLabel={zoteroTitle ? 'Zotero 原题名' : '原文献标题'} originalTitle={zoteroTitle || row.title || row.filename}
                  onSave={async value => { rememberDocumentTitle(await knowledgeApi.renameDocument(row.id, value)) }}
                  onOpen={() => { setOpenedId(row.id); setSource(null); setView('chat'); setMobile('source') }} />
              </div>
              <div className="kw-doc-meta">
                <span>{row.active_version_id && typeof row.page_count === 'number' && typeof row.chunk_count === 'number'
                  ? row.page_count + ' 页 · ' + row.chunk_count + ' 个切片' : ''}</span>
                <small>{!row.enabled ? '已停用' : row.active_version_id ? '可检索' : row.status === 'failed' ? '入库失败' : '处理中'}</small>
              </div>
              {!!row.latest_job?.warnings?.length && <p className="kw-warning">解析有质量提示，请核对原文</p>}
            </article>
          })}</div>
          {!filtered.length && <p className="kw-library-empty">{!base ? '请选择文献库。' :
            !documentsLoaded ? '正在读取文献…' : keyword ? '未找到匹配的文献。' : '此库暂无文献。'}</p>}
        </>} />
    </aside>
    <section className="kw-center" aria-label="文献工作区"><div className="kw-tabs" role="tablist" aria-label="文献工作区视图">{(['chat', 'parsing'] as const).map(tab => <button key={tab} role="tab" id={'kw-' + tab + '-tab'} aria-controls={'kw-' + tab + '-panel'} disabled={!!creating} aria-selected={!creating && view === tab} onClick={() => setView(tab)}>{tab === 'chat' ? '文献对话' : '文档与解析'}</button>)}</div>
      {(error || initialError) && <Alert type="error" title={error || initialError} role="alert" />}
      {rosterError && !creating && <Alert type="error" role="alert" title={'文献列表读取失败：' + rosterError} action={<Button onClick={() => setRosterRevision(value => value + 1)}>重新读取文献</Button>} />}
      {unavailable > 0 && !creating && view === 'chat' && <Alert type="warning" title={`所选文献中有 ${unavailable} 篇目前不可用。`} action={<Button onClick={() => setIds(selected)}>{selected.length ? '仅使用可用文献' : '转为普通对话'}</Button>} />}
      {creating && <LibraryCreate visibility={creating.visibility} initialName={creating.name}
        onCancel={() => { setCreating(null); setMobile(beforeCreate.current) }}
        onCreated={next => { updateBase(next); setCreating(null); changeBase(next.id) }} />}
      <div id="kw-chat-panel" role="tabpanel" aria-labelledby="kw-chat-tab" hidden={!!creating || view !== 'chat'}><KnowledgeChat baseId={id} baseName={base?.name} chatId={chatId} newDraftId={draft} documentTitles={documentTitles}
        scopeLoading={unavailable > 0 || Boolean(id) && !documentsLoaded && (ids.length > 0 || scope === 'all_enabled')} scopeLabel={unavailable ? '所选范围待确认' : !documentsLoaded && (ids.length > 0 || scope === 'all_enabled') ? '正在核对文献范围' : selected.length ? (scope === 'all_enabled' ? '全库 ' : '已选 ') + selected.length + ' 篇文献' : '普通对话'} binding={{ base_id: id || null, scope_mode: scope, document_ids: scope === 'selected' ? selected : [], model_profile_id: model }}
        profiles={profiles} serviceEnabled={serviceEnabled} onModelChange={setModel} onRestoreBinding={restore} onCreated={chat => { onChat(chat.id); history(chat) }} onUpdated={history} onTitleRenamed={rememberTitle} onNew={newConversation} onSource={value => { setOpenedId(null); setSource(value); setMobile(value ? 'source' : 'chat') }} /></div>
      <div id="kw-parsing-panel" role="tabpanel" aria-labelledby="kw-parsing-tab" hidden={!!creating || view !== 'parsing'}>
        {base?.can_manage === true && base.visibility === 'shared' && base.publication_status === 'draft' && <div className="kw-publish">{partialNeeded && <Checkbox checked={partial} onChange={e => setPartial(e.target.checked)}>仅发布成功文献</Checkbox>}
          <Button loading={publishing} disabled={!ready.length || (partialNeeded && !partial) || documents.some(row => row.enabled && ['queued','parsing','indexing'].includes(row.latest_job?.status ?? row.status))} onClick={() => void publish()}>发布共享文献库</Button></div>}
        {id ? <BaseWorkspace baseId={id} rosterRevision={rosterRevision} onRosterError={setRosterError}
          canManage={base?.can_manage === true} visibility={base?.visibility} onDocumentsChange={updateDocuments}
          titleOverrides={documentTitles} /> : <p className="kw-empty">请先选择或新建文献库。</p>}</div>
    </section>
    {showSource && (source ? <KnowledgeSourcePanel selection={source} documents={documents} documentTitles={documentTitles} onClose={closeSource} /> :
      <aside className="kw-source" aria-label="文献详情"><header className="kw-library-heading"><h2>文献详情</h2><Button aria-label="关闭" onClick={closeSource}>关闭</Button></header>{opened && <div className="kw-source-body"><h3>{documentDisplayTitle(opened, documentTitles.get(opened.id))}</h3>{opened.enabled && <a href={knowledgeApi.originalUrl(opened.id)} target="_blank" rel="noreferrer">打开原文</a>}{opened.enabled && /\.pdf$/i.test(opened.filename) && <object type="application/pdf" className="kw-document-preview" aria-label={opened.filename} data={knowledgeApi.originalUrl(opened.id)}><p>请使用“打开原文”查看 PDF。</p></object>}</div>}</aside>)}
  </main>
}
