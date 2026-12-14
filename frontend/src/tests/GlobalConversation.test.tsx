import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, expect, it, vi } from 'vitest'
import { GlobalConversation } from '../components/GlobalConversation'
import { executionPreview } from './executionFixture'
import { ApiError } from '../api/client'
import { renameTitle } from './renameTitle'

const apiMock = vi.hoisted(() => ({ ensureConversation: vi.fn(), sendConversationMessage: vi.fn(), getConversation: vi.fn(), conversationModels: vi.fn(), listConversations: vi.fn(), renameConversation: vi.fn() }))
vi.mock('../api/skills', async original => ({ ...await original<typeof import('../api/skills')>(), skillsApi: { selection: async (_scope: string, id: string) => ({ skill_ids: id === 'fresh' ? ['methods'] : [] }), list: async () => ({ items: [] }) } }))
vi.mock('../api/client', async (importOriginal) => {
  const original = await importOriginal<typeof import('../api/client')>()
  return { ...original, api: { ...original.api, ...apiMock } }
})
const receipt = { type: 'experiment_created', experiment_id: 'created-id', status: 'draft', current_revision: 1, spec: executionPreview.spec }
const assistant = { id: 'a', role: 'assistant', status: 'completed', blocks: [{ type: 'text', text: '已保存实验草稿。' }, receipt] }

beforeEach(() => {
  vi.clearAllMocks()
  apiMock.conversationModels.mockResolvedValue({ items: [{ id: 'default', name: '默认模型', configured: true }, { id: 'other', name: '备用模型', configured: true }] })
  apiMock.listConversations.mockResolvedValue([])
  apiMock.ensureConversation.mockResolvedValue({ id: 'global', experiment_id: null, title: '全局对话', messages: [] })
})

it('starts a fresh conversation directly and uses compact model and depth selections', async () => {
  apiMock.ensureConversation.mockResolvedValueOnce({ id: 'old', experiment_id: null, title: '历史咨询', messages: [assistant] })
    .mockResolvedValueOnce({ id: 'fresh', experiment_id: null, title: '新对话', messages: [] })
  apiMock.sendConversationMessage.mockResolvedValue({ conversation_id: 'fresh', run_id: 'r', request_id: 'q', status: 'completed', conversation_title: 'PPP收敛原因', timings: {},
    user_message: { id: 'u', role: 'user', status: 'completed', blocks: [{ type: 'text', text: '请解释PPP收敛' }] },
    assistant_message: { id: 'a2', role: 'assistant', status: 'completed', blocks: [{ type: 'text', text: '已有解释' }] } })
  const user = userEvent.setup(); render(<GlobalConversation />)
  await screen.findByRole('heading', { name: '历史咨询' })
  await user.click(screen.getByRole('button', { name: '新建对话' }))
  await screen.findByRole('heading', { name: '新对话' })
  expect(screen.queryByText('已保存实验草稿。')).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '主模型' }))
  await user.click(await screen.findByRole('menuitem', { name: '备用模型' }))
  await user.click(screen.getByRole('button', { name: '分析深度' }))
  await user.click(await screen.findByRole('menuitem', { name: '深入' }))
  await user.type(screen.getByRole('textbox', { name: 'Message' }), '请解释PPP收敛')
  await user.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByRole('heading', { name: 'PPP收敛原因' })
  expect(apiMock.ensureConversation).toHaveBeenLastCalledWith(null, true)
  expect(apiMock.sendConversationMessage).toHaveBeenLastCalledWith('fresh', '请解释PPP收敛', expect.any(String), expect.any(AbortSignal), undefined, { model_profile_id: 'other', analysis_depth: 'deep', skill_ids: ['methods'] })
})

it('can reopen a historical conversation without creating an experiment or changing its title', async () => {
  apiMock.listConversations.mockResolvedValue([{ id: 'history', experiment_id: null, title: '双频组合原理' }])
  apiMock.getConversation.mockResolvedValue({ id: 'history', experiment_id: null, title: '双频组合原理', messages: [{ id: 'a3', role: 'assistant', status: 'completed', blocks: [{ type: 'text', text: '保存的回答' }] }] })
  const user = userEvent.setup(); render(<GlobalConversation />)
  await waitFor(() => expect(screen.getByRole('button', { name: '历史对话' })).toBeEnabled())
  await user.click(screen.getByRole('button', { name: '历史对话' }))
  await user.click(await screen.findByRole('menuitem', { name: '双频组合原理' }))
  expect(await screen.findByText('保存的回答')).toBeInTheDocument()
})

it('keeps a new conversation in history when the initial list arrives late', async () => {
  let finish!:(value:unknown)=>void
  apiMock.listConversations.mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve}))
  apiMock.ensureConversation.mockResolvedValueOnce({id:'old',experiment_id:null,title:'旧对话',messages:[]})
    .mockResolvedValueOnce({id:'fresh',experiment_id:null,title:'新对话',messages:[]})
  const user=userEvent.setup();render(<GlobalConversation/>)
  await screen.findByRole('heading',{name:'旧对话'})
  await user.click(screen.getByRole('button',{name:'新建对话'}))
  await screen.findByRole('heading',{name:'新对话'})
  await act(async()=>finish([{id:'old',experiment_id:null,title:'旧对话'}]))
  await user.click(screen.getByRole('button',{name:'历史对话'}))
  expect(await screen.findByRole('menuitem',{name:'新对话'})).toBeInTheDocument()
  expect(screen.getByRole('menuitem',{name:'旧对话'})).toBeInTheDocument()
})

it('keeps a manual title in both views when the first model response arrives later', async () => {
  let complete!: (value: unknown) => void
  apiMock.sendConversationMessage.mockImplementationOnce(() => new Promise(resolve => { complete = resolve }))
  apiMock.renameConversation.mockRejectedValueOnce(new Error('连接中断'))
    .mockResolvedValueOnce({ id: 'global', custom_title: '手动名称' })
  const user = userEvent.setup()
  render(<GlobalConversation />)
  await screen.findByRole('heading', { name: '全局对话' })
  await user.type(screen.getByRole('textbox', { name: 'Message' }), '查询 PPP')
  await user.click(screen.getByRole('button', { name: '发送' }))
  await waitFor(() => expect(apiMock.sendConversationMessage).toHaveBeenCalledTimes(1))

  await renameTitle(user, '重命名对话', ' 手动名称 ')
  expect(await screen.findByText('保存名称失败（连接中断）')).toBeInTheDocument()
  const dialog = within(screen.getByRole('dialog'))
  expect(dialog.getByRole('textbox', { name: '新名称' })).toHaveValue(' 手动名称 ')
  await user.click(dialog.getByRole('button', { name: '保存名称' }))
  await screen.findByRole('heading', { name: '手动名称' })
  expect(apiMock.renameConversation).toHaveBeenLastCalledWith('global', '手动名称')

  await act(async () => complete({
    conversation_id: 'global', run_id: 'r', request_id: 'rq', status: 'completed',
    conversation_title: '系统生成的标题', timings: {},
    user_message: { id: 'u', role: 'user', status: 'completed', blocks: [{ type: 'text', text: '查询 PPP' }] },
    assistant_message: { id: 'a2', role: 'assistant', status: 'completed', blocks: [{ type: 'text', text: '生成的回答' }] },
  }))
  expect(await screen.findByText('生成的回答')).toBeVisible()
  expect(screen.getByRole('heading', { name: '手动名称' })).toBeVisible()
  await user.click(screen.getByRole('button', { name: '历史对话' }))
  expect(await screen.findByRole('menuitem', { name: '手动名称' })).toBeInTheDocument()
})

it('preserves typing during initial hydration and isolates drafts by conversation', async () => {
  let finish!:(value:unknown)=>void
  apiMock.ensureConversation.mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve}))
    .mockResolvedValueOnce({id:'fresh',experiment_id:null,title:'新对话',messages:[]})
  apiMock.listConversations.mockResolvedValue([{id:'old',experiment_id:null,title:'旧对话'}])
  apiMock.getConversation.mockResolvedValue({id:'old',experiment_id:null,title:'旧对话',messages:[]})
  const user=userEvent.setup();render(<GlobalConversation/>)
  const input=screen.getByRole('textbox',{name:'Message'})
  fireEvent.change(input,{target:{value:'尚未发送的内容'}})
  await act(async()=>finish({id:'old',experiment_id:null,title:'旧对话',messages:[]}))
  expect(input).toHaveValue('尚未发送的内容')
  await user.click(screen.getByRole('button',{name:'新建对话'}))
  await screen.findByRole('heading',{name:'新对话'})
  expect(input).toHaveValue('')
  await user.click(screen.getByRole('button',{name:'历史对话'}))
  await user.click(await screen.findByRole('menuitem',{name:'旧对话'}))
  await screen.findByRole('heading',{name:'旧对话'})
  expect(input).toHaveValue('尚未发送的内容')
})

it('shows a persisted creation receipt with configuration and opens its experiment', async () => {
  apiMock.ensureConversation.mockResolvedValue({ id: 'global', experiment_id: null, title: '全局对话', messages: [assistant] })
  const open = vi.fn()
  render(<GlobalConversation onOpenExperiment={open} />)
  expect(await screen.findByText('实验草稿已创建')).toBeInTheDocument()
  expect(screen.getByText(/尚未启动解算/)).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: '进入实验' }))
  expect(open).toHaveBeenCalledWith('created-id')
})

it('renders a new receipt and refreshes the experiment list after a successful turn', async () => {
  apiMock.sendConversationMessage.mockResolvedValue({ conversation_id: 'global', run_id: 'r', request_id: 'q', status: 'completed', timings: {},
    user_message: { id: 'u', role: 'user', status: 'completed', blocks: [{ type: 'text', text: '创建实验' }] }, assistant_message: assistant })
  const created = vi.fn()
  render(<GlobalConversation onExperimentCreated={created} />)
  const user = userEvent.setup()
  await user.type(await screen.findByRole('textbox', { name: /message/i }), '创建实验')
  await user.click(screen.getByRole('button', { name: '发送' }))
  expect(await screen.findByText('实验草稿已创建')).toBeInTheDocument()
  expect(created).toHaveBeenCalledTimes(1)
})

it('recovers a committed creation receipt when its HTTP response is lost', async () => {
  let requestId = ''
  apiMock.sendConversationMessage.mockImplementation(async (_id, _message, request) => {
    requestId = request
    throw new TypeError('Failed to fetch')
  })
  apiMock.getConversation.mockImplementation(async () => ({id:'global',experiment_id:null,title:'全局对话',messages:[
    {id:'u',request_id:requestId,role:'user',status:'completed',blocks:[{type:'text',text:'创建实验'}]},
    {...assistant,request_id:requestId},
  ]}))
  const created = vi.fn()
  render(<GlobalConversation onExperimentCreated={created} />)
  const user=userEvent.setup()
  await user.type(await screen.findByRole('textbox',{name:/message/i}),'创建实验')
  await user.click(screen.getByRole('button',{name:'发送'}))
  expect(await screen.findByText('实验草稿已创建')).toBeInTheDocument()
  expect(screen.getAllByText('创建实验')).toHaveLength(1)
  expect(apiMock.sendConversationMessage).toHaveBeenCalledTimes(1)
  expect(created).toHaveBeenCalledTimes(1)
})

it.each([
  ['context_budget', '本轮输入超过模型的上下文预算，请缩小材料或技能范围，或新建对话后重试。'],
  ['answer_validation', '模型回答未通过格式或引用校验，请重试。'],
  ['output_truncated', '回答过长被截断，请缩小范围或分段提问。'],
])('explains %s failures without exposing provider details and restores the question', async (category, message) => {
  apiMock.sendConversationMessage.mockRejectedValueOnce(new ApiError('RAW_PROVIDER_SECRET', 'model_proposal_error', 502, { category, request_id: '5326ab8e-ded0-4051-8fb5-80a3f13ad0dc' }))
  apiMock.getConversation.mockResolvedValueOnce({ id: 'global', experiment_id: null, title: '全局对话', messages: [] })
  render(<GlobalConversation />)
  await screen.findByRole('heading', { name: '全局对话' })
  const input = screen.getByRole('textbox', { name: 'Message' })
  fireEvent.change(input, { target: { value: '请综合全部材料' } })
  await waitFor(() => expect(screen.getByRole('button', { name: '发送' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '发送' }))
  expect(await screen.findByText(message)).toBeInTheDocument()
  expect(input).toHaveValue('请综合全部材料')
  expect(document.body).not.toHaveTextContent('RAW_PROVIDER_SECRET')
  expect(screen.getByText(/5326ab8e-ded0-4051-8fb5-80a3f13ad0dc/)).toBeInTheDocument()
})
