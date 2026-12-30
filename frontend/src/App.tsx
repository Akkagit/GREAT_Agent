import { useCallback, useEffect, useRef, useState } from 'react'
import './App.css'
import { GlobalConversation } from './components/GlobalConversation'
import { useTitleEdits } from './components/useTitleEdits'
import { Alert, Button, Tag } from 'antd'
import './components/ExecutionPreview.css'
import { api } from './api/client'
import type { ExecutionPreview, ExperimentSpec, ExperimentSummary } from './api/types'
import { ExperimentWorkspace, type WorkbenchView, type WorkbenchSession } from './pages/ExperimentWorkspace'
import { ResizableWorkbench } from './components/ResizableWorkbench'
import { SidebarSplit } from './components/SidebarSplit'
import { KnowledgeWorkspace } from './pages/KnowledgeWorkspace'
import { ResearchWorkspace } from './pages/ResearchWorkspace'
import { SkillsManager } from './components/SkillsManager'
import { hasConnectionLink } from './components/connectionLink'
import { AccountActions } from './components/AccountActions'
import { DesktopDownload, WebBrand, WorkspaceIcon } from './components/WebHeader'
import { ExperimentArchive } from './pages/ExperimentArchive'
import { AdminUsage } from './pages/AdminUsage'
import { researchApi, type ResearchMaterial } from './api/research'
import { SolverConfigurationWorkspace } from './pages/SolverConfigurationWorkspace'
import './pages/WebWorkspace.css'

/* ── 默认实验规格 ────────────────────────────────────────────── */

const initialSpec: ExperimentSpec = {
  schema_version: '1.0',
  workflow: 'pppflt',
  scenario: { mode: 'static', frequency: 'DF', ambiguity: 'float', reset_hours: 0 },
  date_segments: [{ year: 2024, start_doy: 350, end_doy: 350 }],
  excluded_dates: [],
  station_group_id: 'default_15',
  stations: [
    'AHB0', 'BJB0', 'GDA4', 'GSE4', 'GXC4',
    'HBB2', 'HJE2', 'HNB1', 'JL18', 'LNC1',
    'QHA4', 'SCI5', 'SD10', 'SXE4', 'YNJ8',
  ],
  input_profile_id: 'local_default',
  solver_profile_id: 'great_local',
  template_profile_id: 'pppflt_base',
  concurrency: 1,
  outputs: ['flt', 'log'],
}

/* ── 工具函数 ────────────────────────────────────────────────── */

function readLocation(localWorkbench: boolean) {
  const p = new URLSearchParams(window.location.search)
  const workspace = p.get('workspace')
  const view = p.get('view')
  const legacyLink = workspace === 'workbench' || p.has('experiment') || p.has('configuration')
  const fallback = localWorkbench ? 'workbench' : legacyLink || workspace === 'archive' ? 'archive' : 'research'
  return {
    workspace: (workspace === 'knowledge' || workspace === 'research' ? workspace : fallback) as 'workbench' | 'knowledge' | 'research' | 'archive',
    localWorkbench,
    researchSessionId: p.get('research_session') ?? undefined,
    knowledgeBaseId: p.get('knowledge_base') ?? undefined,
    knowledgeChatId: p.get('knowledge_chat') ?? undefined,
    experimentId: p.get('experiment'),
    configurationId: p.get('configuration'),
    view: (view === 'run' || view === 'review' || view === 'plots' ? view : 'plan') as WorkbenchView,
    previewId: p.get('preview'),
  }
}

function writeLocation(location: ReturnType<typeof readLocation>) {
  const params = new URLSearchParams()
  if (location.workspace === 'archive') {
    params.set('workspace', 'archive')
    if (location.experimentId) params.set('experiment', location.experimentId)
  }
  if (location.localWorkbench) {
    if (location.experimentId) params.set('experiment', location.experimentId)
    if (!location.experimentId && location.configurationId) params.set('configuration', location.configurationId)
    if (location.experimentId && location.view !== 'plan') params.set('view', location.view)
    if (location.experimentId && location.previewId) params.set('preview', location.previewId)
  }
  if (location.workspace === 'knowledge') {
    params.set('workspace', 'knowledge')
    if (location.knowledgeBaseId !== undefined) params.set('knowledge_base', location.knowledgeBaseId)
    if (location.knowledgeChatId) params.set('knowledge_chat', location.knowledgeChatId)
  }
  if (location.workspace === 'research') {
    params.set('workspace', 'research')
    if (location.researchSessionId) params.set('research_session', location.researchSessionId)
  }
  window.history.pushState({}, '', params.size ? `?${params}` : window.location.pathname)
}

function dateLabel(item: ExperimentSummary) {
  return item.spec.date_segments
    .map(s => {
      const start = String(s.start_doy).padStart(3, '0')
      const end = s.start_doy === s.end_doy ? '' : `–${String(s.end_doy).padStart(3, '0')}`
      return `${s.year} / DOY ${start}${end}`
    })
    .join('、')
}

const labels: Record<string, string> = {
  not_started: '未启动',
  pending: '等待执行',
  running: '运行中',
  succeeded: '已完成',
  failed: '有失败任务',
  interrupted: '已中断',
  cancelled: '已取消',
}

/* ── 主组件 ──────────────────────────────────────────────────── */

function adminPage(): 'usage' | 'models' | false {
  const value = new URLSearchParams(window.location.search).get('admin')
  return value === 'usage' || value === 'models' ? value : false
}

function App({ localWorkbench = false }: { localWorkbench?: boolean }) {
  const [dashboard,setDashboard]=useState(adminPage)
  function showDashboard(value:ReturnType<typeof adminPage>){
    const url=new URL(window.location.href)
    if(value)url.searchParams.set('admin',value);else url.searchParams.delete('admin')
    window.history.pushState({},'',url);setDashboard(value)
  }
  useEffect(()=>{const pop=()=>setDashboard(adminPage());window.addEventListener('popstate',pop);return()=>window.removeEventListener('popstate',pop)},[])
  /* 路由 & 数据状态 */
  const [route, setRoute] = useState(() => ({ ...readLocation(localWorkbench), generation: 0 }))
  // 直接打开配对链接时，不提前初始化后台对话。已打开的工作区则保留其草稿。
  const [skillsEntry, setSkillsEntry] = useState(() => ({ linked: hasConnectionLink(), visit: 0 }))
  const [knowledgeVisited, setKnowledgeVisited] = useState(!skillsEntry.linked && route.workspace === 'knowledge')
  const [workbenchVisited, setWorkbenchVisited] = useState(!skillsEntry.linked && route.workspace === 'workbench')
  const [researchVisited, setResearchVisited] = useState(!skillsEntry.linked && route.workspace === 'research')
  function visitWorkspace(workspace: typeof route.workspace) {
    if (workspace === 'knowledge') setKnowledgeVisited(true)
    else if (workspace === 'research') setResearchVisited(true)
    else if (workspace === 'workbench') setWorkbenchVisited(true)
  }
  const [researchHandoffError, setResearchHandoffError] = useState<string | null>(null)
  const researchHandoff = useRef(false)
  const routeRef = useRef(route)
  useEffect(() => { routeRef.current = route }, [route])
  const [experiments, setExperiments] = useState<ExperimentSummary[]>([])
  const { titles: experimentTitles, rememberTitle: rememberExperimentTitle } = useTitleEdits()
  const fileTitleEdits = useTitleEdits()
  const [creating, setCreating] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [historyError, setHistoryError] = useState(false)
  const [sessions, setSessions] = useState(() => new Map<string, WorkbenchSession>())

  /* 并发版本号，防止过期异步写入 */
  const refreshVersion = useRef(0)
  const navigationGeneration = useRef(0)

  /* 会话记忆 */
  const remember = useCallback(
    (id: string, value: WorkbenchSession) =>
      setSessions(current => { const next = new Map(current); next.set(id, value); return next }),
    [],
  )
  const rememberCurrent = useCallback(
    (value: WorkbenchSession) => { if (route.experimentId) remember(route.experimentId, value) },
    [route.experimentId, remember],
  )

  /* 刷新实验列表 */
  const refresh = useCallback(async () => {
    const version = ++refreshVersion.current
    try {
      const items = await api.listExperiments()
      if (version === refreshVersion.current) { setExperiments(items); setHistoryError(false) }
    } catch {
      if (version === refreshVersion.current) setHistoryError(true)
    }
  }, [])

  /* 浏览器前进/后退 */
  useEffect(() => {
    const pop = (event: PopStateEvent | HashChangeEvent) => {
      // 浏览器可能先发 popstate。若配对码已从地址栏清除，随后到达的旧 hashchange
      // 不能再卸载正在核对设备的抽屉。
      if (event.type === 'hashchange' && 'newURL' in event && event.newURL && event.newURL !== window.location.href) return
      const linked = hasConnectionLink()
      setSkillsEntry(previous => ({ linked, visit: previous.visit + 1 }))
      const location = readLocation(localWorkbench), previous = routeRef.current
      const next = { ...location, researchSessionId: location.workspace === 'research' ? location.researchSessionId : previous.researchSessionId, knowledgeBaseId: location.workspace === 'knowledge' ? location.knowledgeBaseId : previous.knowledgeBaseId, knowledgeChatId: location.workspace === 'knowledge' ? location.knowledgeChatId : previous.knowledgeChatId, generation: ++navigationGeneration.current }
      if (!linked) visitWorkspace(next.workspace)
      routeRef.current = next; setRoute(next)
    }
    window.addEventListener('popstate', pop)
    window.addEventListener('hashchange', pop)
    return () => { window.removeEventListener('popstate', pop); window.removeEventListener('hashchange', pop) }
  }, [localWorkbench])

  /* 路由变化时拉取实验列表 */
  useEffect(() => {
    if (!localWorkbench) return
    let disposed = false
    const version = ++refreshVersion.current
    api.listExperiments()
      .then(items => { if (!disposed && version === refreshVersion.current) { setExperiments(items); setHistoryError(false) } })
      .catch(() => { if (!disposed && version === refreshVersion.current) setHistoryError(true) })
    return () => { disposed = true }
  }, [route.experimentId, localWorkbench])

  /* 有活跃实验时定时轮询 */
  const active = experiments.some(e => e.run_status === 'running' || e.run_status === 'pending')
  useEffect(() => {
    if (!active) return
    const timer = window.setInterval(() => void refresh(), 4000)
    return () => window.clearInterval(timer)
  }, [active, refresh])

  /* ── 导航 ──────────────────────────────────────────────────── */

  function navigate(
    experimentId: string | null,
    view: WorkbenchView = 'plan',
    previewId: string | null = experimentId === route.experimentId ? route.previewId : null,
  ) {
    const next = { ...routeRef.current, workspace: 'workbench' as const, experimentId, configurationId: null, view, previewId, generation: ++navigationGeneration.current }
    writeLocation(next); routeRef.current = next; setRoute(next); setWorkbenchVisited(true)
  }

  function configure(configurationId = 'new') {
    const next = { ...routeRef.current, workspace: 'workbench' as const, experimentId: null, configurationId, view: 'plan' as const, previewId: null, generation: ++navigationGeneration.current }
    writeLocation(next); routeRef.current = next; setRoute(next); setWorkbenchVisited(true)
  }

  function selectWorkspace(workspace: ReturnType<typeof readLocation>['workspace']) {
    if(dashboard)showDashboard(false)
    if (routeRef.current.workspace === workspace) return
    const next = { ...routeRef.current, workspace, generation: ++navigationGeneration.current }
    writeLocation(next); routeRef.current = next; setRoute(next)
    visitWorkspace(workspace)
  }

  function navigateResearch(sessionId?: string) {
    const previous = routeRef.current
    const next = { ...previous, researchSessionId: sessionId, generation: previous.workspace === 'research' ? ++navigationGeneration.current : previous.generation }
    if (previous.workspace === 'research') writeLocation(next)
    routeRef.current = next; setRoute(next)
  }

  function openArchive(experimentId: string | null = null) {
    const next = { ...routeRef.current, workspace: 'archive' as const, experimentId, configurationId: null, generation: ++navigationGeneration.current }
    writeLocation(next)
    routeRef.current = next
    setRoute(next)
    setDashboard(false)
  }

  async function bringToResearch(material: Extract<ResearchMaterial, { kind: 'experiment' }>) {
    if (researchHandoff.current) return
    researchHandoff.current = true; setResearchHandoffError(null)
    const generation = navigationGeneration.current
    try {
      const session = await researchApi.create({ title: '实验结果分析', materials: [material], model_profile_id: 'default', mode: 'quick' })
      if (generation !== navigationGeneration.current) return
      const next = { ...routeRef.current, workspace: 'research' as const, researchSessionId: session.id, generation: ++navigationGeneration.current }
      writeLocation(next); routeRef.current = next; setRoute(next); setResearchVisited(true)
    } catch (error) { setResearchHandoffError(error instanceof Error ? error.message : '无法创建科研课题，请重试。') }
    finally { researchHandoff.current = false }
  }

  function navigateKnowledge(baseId?: string, chatId?: string) {
    const previous = routeRef.current
    const next = { ...previous, knowledgeBaseId: baseId, knowledgeChatId: chatId, generation: previous.workspace === 'knowledge' ? ++navigationGeneration.current : previous.generation }
    // Delayed discovery may remember a library while the user is on the experiment page.
    if (previous.workspace === 'knowledge') writeLocation(next)
    routeRef.current = next; setRoute(next)
  }

  function prepared(preview: ExecutionPreview) {
    if (route.workspace === 'workbench' && navigationGeneration.current === route.generation) navigate(preview.experiment_id, 'review', preview.id)
  }

  function started() {
    if (route.workspace === 'workbench' && navigationGeneration.current === route.generation) navigate(route.experimentId, 'run', null)
  }

  async function create() {
    setCreating(true)
    setError(null)
    try {
      const value = await api.createExperiment(initialSpec)
      navigate(value.id)
    } catch {
      setError('无法连接本地 API。请确认 GREAT Agent 服务正在运行。')
    } finally {
      setCreating(false)
    }
  }

  /* ── 侧边栏：实验历史 ─────────────────────────────────────── */

  const history = (
    <>
      <header className="history-header">
        <div>
          <h2>实验记录</h2>
        </div>
        <Button onClick={() => navigate(null)}>对话首页</Button>
      </header>

      <SidebarSplit storageKey="great:experiment:history-percent" topLabel="实验记录" bottomLabel="实验文件"
        bottomClassName="workbench-file-links"
        bottom={<><h3>实验文件</h3>{route.experimentId
          ? <nav aria-label="当前实验文件入口">
            <Button size="small" onClick={() => navigate(route.experimentId, 'run', null)}>查看结果文件</Button>
            <Button size="small" onClick={() => navigate(route.experimentId, 'plots', null)}>查看结果图片</Button>
            <Button size="small" onClick={() => navigate(route.experimentId, 'review', null)}>查看归档 XML</Button>
          </nav>
          : <p className="sidebar-note">选择一个实验后查看文件。</p>}</>}
        top={<div className="history-experiments">
        {historyError && (
          <p className="sidebar-note" role="status">历史记录读取失败，请检查本地服务。</p>
        )}
        {experiments.length === 0 && !historyError && (
          <p className="sidebar-note">暂无实验</p>
        )}
        {experiments.map(item => {
          const dates = dateLabel(item)
          const title = experimentTitles.get(item.id) ?? item.custom_title ?? dates
          return <Button
            key={item.id}
            aria-label={`查看实验 ${title === dates ? dates : `${title} ${dates}`} ${item.id}`}
            className={`sidebar-experiment ${item.id === route.experimentId ? 'selected' : ''}`}
            onClick={() => navigate(item.id, item.task_count ? 'run' : 'plan', null)}
          >
            <div>
              <small>Revision {item.current_revision}</small>
              <Tag
                color={
                  item.run_status === 'succeeded' ? 'success'
                    : item.run_status === 'failed' || item.run_status === 'interrupted' ? 'error'
                      : item.run_status === 'running' || item.run_status === 'pending' ? 'blue'
                        : undefined
                }
              >
                {labels[item.run_status] ?? item.run_status}
              </Tag>
            </div>
            <strong>{title}</strong>
            {title !== dates && <span>{dates}</span>}
            <span>
              {item.spec.scenario.mode === 'static' ? '静态' : '动态'}
              {' · '}
              {item.spec.scenario.frequency}
              {' · '}
              {item.spec.scenario.ambiguity === 'float' ? '浮点解' : '固定解'}
              {' · '}
              {item.spec.stations.length} 站
            </span>
            {item.task_count > 0 && (
              <p className="history-count">
                已成功 {item.succeeded_count} / {item.task_count} 个日任务
              </p>
            )}
          </Button>
        })}
      </div>} />
    </>
  )

  /* ── 首页主体 ──────────────────────────────────────────────── */

  const home = (
    <main className="experiment-home">
      <h1>新建实验</h1>
      <p>选择解算程序与任务，导入算例 XML，按需修改参数并绑定自己的输入文件。</p>
      <Button type="primary" onClick={() => configure()}>选择程序与算例</Button>
      <h2 style={{ fontSize: 14, marginTop: 30 }}>既有 PPPFLT 快速入口</h2>
      <dl className="experiment-defaults"><div><dt>方案</dt><dd>静态 · DF · Float</dd></div><div><dt>日期</dt><dd>2024 / DOY 350</dd></div><div><dt>测站</dt><dd>15 个</dd></div></dl>

      {error && <Alert className="error-banner" type="error" role="alert" title={error} />}

      <Button disabled={creating} onClick={() => void create()}>
        {creating ? '正在创建…' : '创建实验并进入规划台'}
      </Button>

    </main>
  )

  /* ── 渲染 ──────────────────────────────────────────────────── */

  return (
    <div className={localWorkbench ? 'application' : 'application web-application'}>
      {/* 顶栏 */}
      <header className="application-header">
        {localWorkbench ? <Button className="application-brand" onClick={() => navigate(null)} aria-label="实验首页">
          <span className="brand-symbol" aria-hidden="true">G</span>
          <span>
            <strong>GREAT Agent</strong>
          </span>
        </Button> : <WebBrand />}
        <nav className="application-workspace-tabs" role="tablist" aria-label="工作空间">
          {localWorkbench && <button id="workspace-workbench-tab" role="tab" aria-selected={route.workspace === 'workbench'} aria-controls="workspace-workbench-panel" onClick={() => selectWorkspace('workbench')}>实验工作台</button>}
          {(localWorkbench ? ['knowledge', 'research'] as const : ['research', 'knowledge'] as const).map(workspace =>
            <button key={workspace} id={`workspace-${workspace}-tab`} role="tab" aria-selected={!dashboard && route.workspace === workspace}
              aria-controls={`workspace-${workspace}-panel`} onClick={() => selectWorkspace(workspace)}>
              {!localWorkbench && <WorkspaceIcon name={workspace} />}{workspace === 'research' ? '科研分析' : '文献知识库'}
            </button>)}
        </nav>
        {!localWorkbench && <DesktopDownload />}
        <SkillsManager key={skillsEntry.visit} label={localWorkbench ? '技能管理' : '工具与技能'} initialConnections={skillsEntry.linked}
          onClose={() => { setSkillsEntry(entry => ({ ...entry, linked: false })); visitWorkspace(route.workspace) }} />
        <AccountActions onDashboard={showDashboard} onArchive={localWorkbench ? undefined : () => openArchive()} />
      </header>
      {researchHandoffError && <Alert role="alert" type="error" title={researchHandoffError} closable onClose={() => setResearchHandoffError(null)} />}

      {/* 主内容区 */}
      {dashboard&&<AdminUsage page={dashboard} onPage={showDashboard} onBack={()=>showDashboard(false)}/>}
      {!localWorkbench && !dashboard && route.workspace === 'archive' && !skillsEntry.linked &&
        <ExperimentArchive experimentId={route.experimentId} fromConfiguration={!!route.configurationId}
          onSelect={openArchive} onResearch={material => void bringToResearch(material)} />}
      {localWorkbench && <div className="application-workspace" id="workspace-workbench-panel" role="tabpanel" aria-labelledby="workspace-workbench-tab" hidden={!!dashboard || route.workspace !== 'workbench'}>
      {(workbenchVisited || route.workspace === 'workbench') && (workbenchVisited && route.configurationId && !route.experimentId ? (
        <SolverConfigurationWorkspace configurationId={route.configurationId} history={history} onNavigate={configure} onClose={() => navigate(null)} />
      ) : workbenchVisited && route.experimentId ? (
        <ExperimentWorkspace
          key={route.experimentId}
          experimentId={route.experimentId}
          history={history}
          view={route.view}
          previewId={route.previewId}
          onViewChange={view => navigate(route.experimentId, view)}
          onPrepared={prepared}
          onRun={started}
          onChanged={() => void refresh()}
          customTitle={experimentTitles.get(route.experimentId)}
          onExperimentRenamed={rememberExperimentTitle}
          session={sessions.get(route.experimentId)}
          onSessionChange={rememberCurrent}
          onResearch={material => void bringToResearch(material)}
        />
      ) : (
        <ResizableWorkbench hideLayoutTools labels={{history:'实验',center:'对话',chat:'新建实验'}} history={history}
          center={<GlobalConversation deferStart={!workbenchVisited} onOpenExperiment={id=>navigate(id)} onExperimentCreated={()=>void refresh()} />}
          chat={home} />
      ))}
      </div>}
      <div className="application-workspace application-knowledge-content" id="workspace-knowledge-panel" role="tabpanel" aria-labelledby="workspace-knowledge-tab" hidden={!!dashboard || route.workspace !== 'knowledge'}>
        {knowledgeVisited && <KnowledgeWorkspace baseId={route.knowledgeBaseId} chatId={route.knowledgeChatId} onLocationChange={navigateKnowledge} fileTitleEdits={fileTitleEdits} />}
      </div>
      <div className="application-workspace" id="workspace-research-panel" role="tabpanel" aria-labelledby="workspace-research-tab" hidden={!!dashboard || route.workspace !== 'research'}>
        {researchVisited && <ResearchWorkspace sessionId={route.researchSessionId} onLocationChange={navigateResearch} fileTitleEdits={fileTitleEdits} />}
      </div>
    </div>
  )
}

export default App
