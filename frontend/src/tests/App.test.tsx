import { act, fireEvent, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import App from '../App'
import release from '../../desktop-release.json'
import entryHtml from '../../index.html?raw'
import type { ReactNode } from 'react'
import type { ExecutionPreview } from '../api/types'

const workspaceMock = vi.hoisted(() => ({ callbacks: [] as Array<{id:string;onPrepared:(value:ExecutionPreview)=>void;onRun:()=>void}> }))

const apiMock = vi.hoisted(() => ({
  conversationModels: vi.fn(), listConversations: vi.fn(), ensureConversation: vi.fn(), sendConversationMessage: vi.fn(),
  createExperiment: vi.fn(),
  listExperiments: vi.fn(),
  getExperimentMonitor: vi.fn(),
  getTaskResults: vi.fn(),
  getTaskXml: vi.fn(),
}))

vi.mock('../api/skills', async original => ({ ...await original<typeof import('../api/skills')>(), skillsApi: {
  selection: async () => ({ skill_ids: [] }), list: async () => ({ items: [], can_manage: false }),
} }))
vi.mock('../api/client', async (importOriginal) => {
  const original = await importOriginal<typeof import('../api/client')>()
  return { ...original, api: { ...original.api, ...apiMock } }
})

vi.mock('../pages/ExperimentWorkspace', () => ({
  ExperimentWorkspace: ({ experimentId, view, history, onViewChange, onPrepared, onRun }: { experimentId: string; view: string; history: ReactNode; onViewChange: (view: string) => void;onPrepared:(value:ExecutionPreview)=>void;onRun:()=>void }) => {
    workspaceMock.callbacks.push({id:experimentId,onPrepared,onRun})
    return <>{history}<div>{view==='run'?'运行看板':'实验工作区'} {experimentId}</div><button onClick={()=>onViewChange('plan')}>参数解析</button></>
  },
}))

vi.mock('../pages/RunDashboard', () => ({
  RunDashboard: ({ experimentId }: { experimentId: string }) => (
    <div>运行看板 {experimentId}</div>
  ),
}))

vi.mock('../pages/KnowledgeWorkspace', () => ({
  KnowledgeWorkspace: ({ baseId, chatId, onLocationChange }: { baseId?: string; chatId?: string; onLocationChange: (baseId?: string, chatId?: string) => void }) => <section aria-label="知识页面测试"><p>知识页 {baseId} {chatId}</p><input aria-label="知识页草稿" defaultValue="" /><button onClick={() => onLocationChange('base-selected', 'chat-selected')}>选择知识会话</button></section>,
}))

vi.mock('../components/ConnectorCenter', () => ({ ConnectorCenter: () => <section aria-label="连接中心页面测试">设备与服务</section> }))

describe('App entry', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    workspaceMock.callbacks=[]
    window.history.replaceState({}, '', '/')
    apiMock.createExperiment.mockResolvedValue({
      id: 'exp-created',
      status: 'draft',
      current_revision: 1,
    })
    apiMock.listExperiments.mockResolvedValue([])
    apiMock.conversationModels.mockResolvedValue({items:[{id:'default',name:'默认模型',configured:true}]})
    apiMock.listConversations.mockResolvedValue([])
    apiMock.ensureConversation.mockResolvedValue({id:'global-conversation',experiment_id:null,title:'GNSS',messages:[]})
  })

  it('provides account settings and a POST logout form in the shared header', () => {
    render(<App localWorkbench />)
    expect(screen.getByRole('link', { name: '账号设置' })).toHaveAttribute('href', '/account')
    const logout = screen.getByRole('button', { name: '退出登录' })
    expect(logout).toHaveAttribute('type', 'submit')
    expect(logout.closest('form')).toHaveAttribute('method', 'post')
    expect(logout.closest('form')).toHaveAttribute('action', '/api/v1/auth/logout')
  })

  it('shows account management after the server confirms administrator identity', async () => {
    const identityFetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(
      JSON.stringify({ id: 1, username: 'owner', role: 'admin' }),
      { status: 200, headers: { 'Content-Type': 'application/json' } },
    ))
    try {
      render(<App localWorkbench />)
      expect(await screen.findByRole('link', { name: '账号管理' })).toHaveAttribute('href', '/admin/accounts')
    } finally {
      identityFetch.mockRestore()
    }
  })

  it('supports durable global GNSS consultation without creating an experiment',async()=>{
    apiMock.sendConversationMessage.mockResolvedValue({conversation_id:'global-conversation',run_id:'run',request_id:'request',status:'completed',timings:{},user_message:{id:'u',role:'user',status:'completed',blocks:[{type:'text',text:'解释 PPP'}]},assistant_message:{id:'a',role:'assistant',status:'completed',blocks:[{type:'text',text:'PPP 使用精密轨道和钟差。'}]}})
    const user=userEvent.setup()
    render(<App localWorkbench />)
    await user.type(await screen.findByRole('textbox',{name:/message/i}),'解释 PPP')
    await user.click(screen.getByRole('button',{name:'发送'}))
    expect(await screen.findByText('PPP 使用精密轨道和钟差。')).toBeInTheDocument()
    expect(apiMock.ensureConversation).toHaveBeenCalledWith(null)
    expect(apiMock.createExperiment).not.toHaveBeenCalled()
  })

  it('shows two web tabs without polling experiments and keeps drafts when opening downloads', async () => {
    const user = userEvent.setup()
    window.history.replaceState({}, '', '/?workspace=knowledge')
    render(<App />)
    expect(within(screen.getByRole('tablist', { name: '工作空间' })).getAllByRole('tab').map(el => el.textContent))
      .toEqual(['科研分析', '文献知识库'])
    expect(screen.getByRole('link', { name: 'GREAT Assistant 官网' })).toHaveAttribute('href', '/')
    expect(screen.getByRole('button', { name: '工具与技能' })).toBeVisible()
    const draft = screen.getByLabelText('知识页草稿')
    await user.type(draft, '未发送的草稿')
    await user.click(screen.getByRole('button', { name: '下载桌面版' }))
    const modal = await screen.findByRole('dialog')
    const dialog = within(modal)
    expect(dialog.getByRole('link', { name: '下载普通版' })).toHaveAttribute('href', '/downloads/GREAT-Assistant-Setup-' + release.version + '-x64.exe')
    const store = dialog.getByRole('link', { name: /Microsoft Store.*推荐/ })
    expect(dialog.getAllByRole('link')[0]).toBe(store)
    expect(store).toHaveClass('ant-btn-primary')
    expect(store).toHaveAttribute('href', 'https://apps.microsoft.com/detail/9P05MHML6STH')
    expect(store).toHaveAttribute('target', '_blank')
    expect(store).toHaveAttribute('rel', expect.stringContaining('noreferrer'))
    expect(dialog.getByRole('link', { name: '安装指南' })).toHaveAttribute('href', '/#guide')
    expect(dialog.getByRole('link', { name: 'GitHub 版本说明' })).toHaveAttribute('href', 'https://github.com/Akkagit/GREAT-Assistant-Releases/releases/tag/v' + release.version)
    const label = 'v' + release.version + (release.prerelease ? ' 预发布版' : ' 正式版')
    expect(modal).toHaveTextContent(label)
    expect(dialog.getByRole('link', { name: 'SHA-256 校验' })).toHaveAttribute('href', '/downloads/SHA256SUMS.txt')
    await user.keyboard('{Escape}')
    expect(draft).toHaveValue('未发送的草稿')
    expect(apiMock.listExperiments).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: '账号菜单' }))
    await user.click(await screen.findByRole('button', { name: '历史实验归档' }))
    expect(await screen.findByText('暂无历史实验。')).toBeVisible()
    await user.click(screen.getByRole('tab', { name: '文献知识库' }))
    expect(draft).toHaveValue('未发送的草稿')
    expect(window.location.search).toBe('?workspace=knowledge')
  })

  it('opens a legacy experiment link as an archive with file access and no solver controls', async () => {
    const { executionPreview } = await import('./executionFixture')
    window.history.replaceState({}, '', '/?experiment=historic-350&view=run')
    apiMock.listExperiments.mockResolvedValue([{ id: 'historic-350', spec: executionPreview.spec, task_count: 1, succeeded_count: 1 }])
    apiMock.getExperimentMonitor.mockResolvedValue({ tasks: [{ id: 'task', year: 2024, doy: 350, attempts: [{ id: 'run1', number: 1 }] }] })
    apiMock.getTaskResults.mockResolvedValue([{ filename: 'position.flt', size_bytes: 1024, url: '/api/v1/tasks/result' }])
    apiMock.getTaskXml.mockRejectedValue(new Error('missing'))
    render(<App />)
    expect(screen.getByRole('heading', { name: '历史实验归档' })).toBeVisible()
    expect(await screen.findByRole('link', { name: 'position.flt' })).toHaveAttribute('download', 'position.flt')
    expect(screen.queryByRole('tab', { name: '实验工作台' })).not.toBeInTheDocument()
    expect(screen.queryByText('新建实验')).not.toBeInTheDocument()
    expect(apiMock.createExperiment).not.toHaveBeenCalled()
    expect(workspaceMock.callbacks).toHaveLength(0)
  })

  it('opens the durable research workspace from a direct URL', async () => {
    window.history.replaceState({}, '', '/?workspace=research&research_session=research-1')
    render(<App />)
    expect(screen.getByRole('tab', { name: '科研分析' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('tabpanel', { name: '科研分析' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: '新建实验' })).not.toBeInTheDocument()
  })

  it.each(['/?workspace=connectors', '/#connector_code=ABCD-EFGH', '/?connector_authorization=22222222-2222-4222-8222-222222222222', '/#connector_request=demo'])('opens connector links inside the skill drawer: %s', async location => {
    window.history.replaceState({}, '', location)
    render(<App />)
    const drawer = within(await screen.findByRole('dialog'))
    expect(drawer.getByRole('button', { name: '连接中心' })).toHaveAttribute('aria-pressed', 'true')
    expect(drawer.getByRole('region', { name: '连接中心页面测试' })).toBeVisible()
    expect(screen.queryByRole('tab', { name: '连接中心' })).not.toBeInTheDocument()
    expect(apiMock.ensureConversation).not.toHaveBeenCalled()
  })

  it('ignores a delayed hashchange after the assistant has consumed the pairing code', async () => {
    window.history.replaceState({}, '', '/?experiment=exp-A')
    render(<App />)
    const url = window.location.href + '#connector_code=ABCD-EFGH'
    window.history.pushState({}, '', url)
    fireEvent(window, new PopStateEvent('popstate'))
    const panel = await screen.findByRole('region', { name: '连接中心页面测试' })
    window.history.replaceState({}, '', '/?experiment=exp-A')
    fireEvent(window, new HashChangeEvent('hashchange', { newURL: url }))
    expect(panel).toBeVisible()
  })

  it('loads the underlying conversation only after closing a cold connection link', async () => {
    const user = userEvent.setup()
    window.history.replaceState({}, '', '/?workspace=connectors&request_id=demo&keep=1#notes')
    render(<App localWorkbench />)
    await screen.findByRole('region', { name: '连接中心页面测试' })
    expect(apiMock.ensureConversation).not.toHaveBeenCalled()
    await user.keyboard('{Escape}')
    expect(window.location.search + window.location.hash).toBe('?keep=1#notes')
    expect(apiMock.ensureConversation).toHaveBeenCalledWith(null)
  })

  it('keeps the experiment and its review URL intact while opening and closing connections', async () => {
    window.history.replaceState({}, '', '/?experiment=exp-A&view=review&preview=preview-A')
    const user = userEvent.setup(); render(<App localWorkbench />)
    expect(within(screen.getByRole('tablist', { name: '工作空间' })).getAllByRole('tab').map(el => el.textContent))
      .toEqual(['实验工作台', '文献知识库', '科研分析'])
    await user.click(screen.getByRole('button', { name: '技能管理' }))
    await user.click(await screen.findByRole('button', { name: '连接中心' }))
    expect(screen.getByRole('region', { name: '连接中心页面测试' })).toBeVisible()
    expect(new URLSearchParams(window.location.search).get('experiment')).toBe('exp-A')
    await user.keyboard('{Escape}')
    expect(window.location.search).toBe('?experiment=exp-A&view=review&preview=preview-A')
    expect(screen.getByText('实验工作区 exp-A')).toBeVisible()
    expect(screen.queryByRole('region', { name: '连接中心页面测试' })).not.toBeInTheDocument()
  })

  it('restores connector callbacks on history navigation without clearing a knowledge draft', async () => {
    const user = userEvent.setup()
    const base = '/?workspace=knowledge&knowledge_base=base-A&knowledge_chat=chat-A'
    window.history.replaceState({}, '', base)
    render(<App />)
    const draft = screen.getByLabelText('知识页草稿')
    await user.type(draft, '未发送的草稿')
    window.history.pushState({}, '', base + '#connector_code=ABCD-EFGH&section=refs')
    fireEvent(window, new HashChangeEvent('hashchange'))
    expect(await screen.findByRole('region', { name: '连接中心页面测试' })).toBeVisible()
    await user.click(screen.getByRole('button', { name: '已安装' }))
    expect(window.location.search + window.location.hash).toBe(base.slice(1) + '#section=refs')
    window.history.replaceState({}, '', base)
    fireEvent(window, new PopStateEvent('popstate'))
    expect(screen.queryByRole('region', { name: '连接中心页面测试' })).toBeNull()
    expect(screen.getByLabelText('知识页草稿')).toHaveValue('未发送的草稿')
  })

  it('creates the first experiment instead of opening a fake local id', async () => {
    const user = userEvent.setup()
    render(<App localWorkbench />)

    expect(screen.getByRole('heading', { name: '新建实验' })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '创建实验并进入规划台' }))

    expect(await screen.findByText('实验工作区 exp-created')).toBeInTheDocument()
    expect(window.location.search).toBe('?experiment=exp-created')
  })

  it('opens a conversation-created draft through the real app navigation', async () => {
    const { executionPreview } = await import('./executionFixture')
    apiMock.ensureConversation.mockResolvedValue({id:'global-conversation',experiment_id:null,title:'GNSS',messages:[{
      id:'created',role:'assistant',status:'completed',blocks:[{type:'experiment_created',experiment_id:'chat-created',status:'draft',current_revision:1,spec:executionPreview.spec}],
    }]})
    const user=userEvent.setup()
    render(<App localWorkbench />)
    await user.click(await screen.findByRole('button',{name:'进入实验'}))
    expect(await screen.findByText('实验工作区 chat-created')).toBeInTheDocument()
    expect(window.location.search).toBe('?experiment=chat-created')
    expect(apiMock.createExperiment).not.toHaveBeenCalled()
  })

  it('shows startup guidance when the built page is opened as a file', () => {
    const page = new DOMParser().parseFromString(entryHtml, 'text/html')
    const fallbackScript = [...page.scripts].find((script) =>
      script.textContent.includes('file-entry-notice'),
    )
    expect(fallbackScript).toBeDefined()
    Function('window', 'document', fallbackScript!.textContent)(
      { location: { protocol: 'file:' } },
      page,
    )

    const notice = page.querySelector<HTMLElement>('[role="alert"]')
    expect(notice).not.toBeNull()
    expect(notice!.hasAttribute('hidden')).toBe(false)
    expect(notice!.textContent).toContain('http://127.0.0.1:8765')
  })

  it('opens a real historical experiment in monitoring without creating or running it', async () => {
    const { executionPreview } = await import('./executionFixture')
    apiMock.listExperiments.mockResolvedValue([{ id: 'historic-350', status: 'ready', current_revision: 1, spec: { ...executionPreview.spec, date_segments: [{ year: 2024, start_doy: 350, end_doy: 350 }] }, task_count: 1, succeeded_count: 1, run_status: 'succeeded' }])
    const user = userEvent.setup()
    render(<App localWorkbench />)
    await user.click(await screen.findByRole('button', { name: /查看实验.*350/ }))
    expect(await screen.findByText('运行看板 historic-350')).toBeInTheDocument()
    expect(apiMock.createExperiment).not.toHaveBeenCalled()
    expect(window.location.search).toContain('view=run')
    await user.click(screen.getByRole('button', { name: '参数解析' }))
    expect(await screen.findByText('实验工作区 historic-350')).toBeInTheDocument()
  })

  it('ignores completion callbacks from the old A route after navigating A to B to A', async () => {
    const { executionPreview }=await import('./executionFixture')
    window.history.replaceState({},'', '/?experiment=exp-A')
    apiMock.listExperiments.mockResolvedValue(['exp-A','exp-B'].map(id=>({id,status:'draft',current_revision:1,spec:executionPreview.spec,task_count:0,succeeded_count:0,run_status:'not_started'})))
    const user=userEvent.setup()
    render(<App localWorkbench />)
    const old=workspaceMock.callbacks.find(item=>item.id==='exp-A')!
    await user.click(await screen.findByRole('button',{name:/查看实验.*exp-B$/}))
    await user.click(await screen.findByRole('button',{name:/查看实验.*exp-A$/}))
    const location=window.location.search
    await act(async()=>{old.onPrepared({...executionPreview,experiment_id:'exp-A'})})
    expect(window.location.search).toBe(location)
    await act(async()=>{old.onRun()})
    expect(window.location.search).toBe(location)
    expect(apiMock.createExperiment).not.toHaveBeenCalled()
  })

  it('opens the knowledge workspace as a full page and keeps experiment URL state while switching tabs', async () => {
    window.history.replaceState({}, '', '/?experiment=exp-A&view=review&preview=preview-A')
    const user = userEvent.setup()
    render(<App localWorkbench />)
    await user.click(screen.getByRole('tab', { name: '文献知识库' }))
    expect(screen.getByRole('region', { name: '知识页面测试' })).toBeVisible()
    expect(screen.getByText('实验工作区 exp-A')).not.toBeVisible()
    let params = new URLSearchParams(window.location.search)
    expect(params.get('workspace')).toBe('knowledge')
    expect(params.get('experiment')).toBe('exp-A')
    expect(params.get('view')).toBe('review')
    expect(params.get('preview')).toBe('preview-A')
    await user.type(screen.getByRole('textbox', { name: '知识页草稿' }), '保留文献问题')
    await user.click(screen.getByRole('button', { name: '选择知识会话' }))
    params = new URLSearchParams(window.location.search)
    expect(params.get('knowledge_base')).toBe('base-selected')
    expect(params.get('knowledge_chat')).toBe('chat-selected')
    await user.click(screen.getByRole('tab', { name: '实验工作台' }))
    expect(screen.getByText('实验工作区 exp-A')).toBeVisible()
    expect(window.location.search).toBe('?experiment=exp-A&view=review&preview=preview-A')
    await user.click(screen.getByRole('tab', { name: '文献知识库' }))
    expect(screen.getByRole('textbox', { name: '知识页草稿' })).toHaveValue('保留文献问题')
    expect(new URLSearchParams(window.location.search).get('knowledge_chat')).toBe('chat-selected')
    expect(apiMock.createExperiment).not.toHaveBeenCalled()
  })

  it('restores direct knowledge links and preserves the global consultation draft across page tabs', async () => {
    window.history.replaceState({}, '', '/?workspace=knowledge&knowledge_base=base-link&knowledge_chat=chat-link')
    const user = userEvent.setup()
    render(<App localWorkbench />)
    expect(screen.getByText('知识页 base-link chat-link')).toBeVisible()
    await user.click(screen.getByRole('tab', { name: '实验工作台' }))
    const input = await screen.findByRole('textbox', { name: /message/i })
    await user.type(input, '保留实验咨询草稿')
    await user.click(screen.getByRole('tab', { name: '文献知识库' }))
    await user.click(screen.getByRole('tab', { name: '实验工作台' }))
    expect(screen.getByRole('textbox', { name: /message/i })).toHaveValue('保留实验咨询草稿')
    expect(apiMock.createExperiment).not.toHaveBeenCalled()
  })

  it('responds to browser workspace history and ignores experiment completion after leaving its tab', async () => {
    const { executionPreview } = await import('./executionFixture')
    window.history.replaceState({}, '', '/?experiment=exp-A&view=review&preview=preview-A')
    const user = userEvent.setup()
    render(<App localWorkbench />)
    const old = workspaceMock.callbacks.find(item => item.id === 'exp-A')!
    await user.click(screen.getByRole('tab', { name: '文献知识库' }))
    const location = window.location.search
    await act(async () => { old.onPrepared({ ...executionPreview, experiment_id: 'exp-A' }); old.onRun() })
    expect(window.location.search).toBe(location)
    window.history.replaceState({}, '', '/?experiment=exp-A&view=review&preview=preview-A')
    fireEvent.popState(window)
    expect(screen.getByRole('tab', { name: '实验工作台' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByText('实验工作区 exp-A')).toBeVisible()
  })
})
