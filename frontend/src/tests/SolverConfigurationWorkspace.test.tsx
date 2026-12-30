import { useState } from 'react'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { SolverConfigurationWorkspace } from '../pages/SolverConfigurationWorkspace'
import { matchSolverInputs, type SolverCatalog, type SolverDraft } from '../api/solverConfigurations'

const mock = vi.hoisted(() => ({ catalog: vi.fn(), list: vi.fn(), create: vi.fn(), get: vi.fn(), propose: vi.fn(), accept: vi.fn(), bind: vi.fn(), replaceFiles: vi.fn(), check: vi.fn(), original: vi.fn(), upload: vi.fn(), bundleUrl: vi.fn() }))
vi.mock('../api/solverConfigurations', async original => ({ ...await original<typeof import('../api/solverConfigurations')>(), solverConfigurations: mock }))

const catalog: SolverCatalog = {
  programs: [{ id: 'great_pvt', label: 'GREAT-PVT', description: 'PPP / RTK 定位' }, { id: 'great_upd', label: 'GREAT-UPD', description: 'WL / EWL / NL 估计' }],
  variants: [{ id: 'pvt_native', program: 'great_pvt', label: 'PVT 原生 XML', tasks: ['PPPFLT', 'RTKFLT'] }, { id: 'upd_classic', program: 'great_upd', label: '独立 UPD', tasks: ['WL', 'NL'] }],
  execution_supported: false, capability_note: '网页执行仍使用原有 PPPFLT 计划入口。', limits: { max_file_bytes: 256 * 1024 ** 2, max_files: 1000, max_total_bytes: 4 * 1024 ** 3 },
}
const base: SolverDraft = {
  id: 'config-1', revision: 1, variant: 'upd_classic', task: 'NL', filename: 'UPD_NL.xml', created_at: '2026-12-09',
  fields: [{ id: 'interval', label: '采样间隔（秒）', path: 'gen/int', kind: 'number', choices: [], minimum: 0.01, maximum: 86400, group: '基础参数' }, { id: 'stations', label: '参与测站', path: 'gen/rec', kind: 'stations', choices: [], minimum: null, maximum: null, group: '基础参数' }],
  values: { interval: 30, stations: 'ABMF' }, original_values: { interval: 30, stations: 'ABMF' }, changes: {}, bindings: {}, excluded: [],
  inputs: [{ id: 'ambupd:0', tag: 'ambupd', role: 'ambupd', label: '浮点模糊度 AMBUPD', requested: 'ABMF_ambupd_2019307', required: true }, { id: 'upd:0', tag: 'upd', role: 'upd', label: '宽巷产品 WL UPD', requested: 'upd_wl_2019307_E', required: true }],
  unknown_inputs: [], outputs: ['log', 'upd'], inherited_note: '其他节点保留。', files: [], execution_supported: false,
}
let current: SolverDraft
function Harness({ initial = 'new' }: { initial?: string }) { const [id, setId] = useState(initial); return <SolverConfigurationWorkspace configurationId={id} history={<p>原有实验历史</p>} onNavigate={setId} onClose={vi.fn()} /> }

beforeEach(() => {
  vi.clearAllMocks(); current = structuredClone(base)
  mock.catalog.mockResolvedValue(catalog); mock.list.mockResolvedValue({ items: [] }); mock.get.mockImplementation(async () => current)
  mock.create.mockImplementation(async () => current)
  mock.propose.mockResolvedValue({ id: 'proposal-1', base_revision: 1, changes: { interval: 60 }, diff: [{ field: 'interval', label: '采样间隔（秒）', before: 30, after: 60 }] })
  mock.accept.mockImplementation(async () => { current = { ...current, revision: 2, values: { ...current.values, interval: 60 }, changes: { interval: 60 } }; return current })
})

describe('solver configuration workbench', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('grows the assistant input without field-sizing and shrinks it after clearing', async () => {
    vi.stubGlobal('CSS', { ...window.CSS, supports: () => false })
    vi.stubGlobal('innerHeight', 670)
    render(<Harness initial="config-1" />)
    const input = screen.getByRole<HTMLTextAreaElement>('textbox', { name: '描述参数修改' })
    await waitFor(() => expect(input).toBeEnabled())
    expect(input).not.toHaveAttribute('rows', '3')
    // jsdom has no layout. Only a reset to auto lets scrollHeight shrink.
    Object.defineProperty(input, 'scrollHeight', { get: () =>
      Math.max(52, input.value.split('\n').length * 24, parseFloat(input.style.height) || 0),
    })
    const change = (value: string) => fireEvent.change(input, { target: { value } })
    change('采样')
    expect(input.style.height).toBe('52px')
    change('采样\n测站\n时段')
    expect(input).toHaveValue('采样\n测站\n时段')
    expect(input.style.height).toBe('72px')
    change('采样\n'.repeat(12))
    expect(parseFloat(input.style.height)).toBeCloseTo(160.8)
    for (const [viewport, cap] of [[400, 110], [900, 216], [1200, 220]]) {
      vi.stubGlobal('innerHeight', viewport)
      fireEvent.resize(window)
      expect(input.style.height).toBe(`${cap}px`)
    }
    change('')
    expect(input).toHaveValue('')
    expect(input.style.height).toBe('52px')
  })

  it('leaves the assistant height to native field-sizing when supported', async () => {
    vi.stubGlobal('CSS', { ...window.CSS, supports: (property: string, value: string) =>
      property === 'field-sizing' && value === 'content' })
    render(<Harness initial="config-1" />)
    const input = screen.getByRole('textbox', { name: '描述参数修改' })
    await waitFor(() => expect(input).toBeEnabled())
    fireEvent.change(input, { target: { value: '采样\n测站\n时段' } })
    expect(input.style.height).toBe('')
  })

  it('selects program and task before loading a case and displays UPD-specific inputs', async () => {
    const user = userEvent.setup(); render(<Harness />)
    await user.click(await screen.findByRole('button', { name: /GREAT-UPD/ }))
    await user.selectOptions(screen.getByRole('combobox', { name: '任务类型' }), 'NL')
    await user.click(screen.getByRole('button', { name: '载入模板' }))
    expect(mock.create).toHaveBeenCalledWith({ variant: 'upd_classic', task: 'NL', template: true }, expect.any(AbortSignal))
    expect(await screen.findByRole('combobox', { name: '绑定 ambupd:0' })).toBeVisible()
    expect(screen.getByRole('combobox', { name: '绑定 upd:0' })).toBeVisible()
    expect(screen.queryByText('静态')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '生成 XML 并预览' })).toBeDisabled()
  })

  it('manual edits stay pending until accepted and require a fresh check', async () => {
    const user = userEvent.setup(); render(<Harness initial="config-1" />)
    await user.click(await screen.findByRole('button', { name: '手动调整参数' }))
    const interval = screen.getByRole('spinbutton', { name: '采样间隔（秒）' })
    fireEvent.change(interval, { target: { value: '60' } })
    await user.click(screen.getByRole('button', { name: '预览参数修改' }))
    expect(await screen.findByText('参数修改提案')).toBeVisible()
    expect(screen.getByText('30')).toBeVisible()
    expect(screen.getByRole('button', { name: '检查配置与输入' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '接受修改' }))
    expect(await screen.findByText('60')).toBeVisible()
    expect(screen.queryByText('参数修改提案')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '生成 XML 并预览' })).toBeDisabled()
    expect(mock.accept).toHaveBeenCalledWith('config-1', 'proposal-1', expect.any(AbortSignal))
  })

  it('natural language submits against the current revision and cancellation preserves accepted values', async () => {
    const user = userEvent.setup(); render(<Harness initial="config-1" />)
    const box = await screen.findByRole('textbox', { name: '描述参数修改' })
    await waitFor(() => expect(box).toBeEnabled())
    await user.type(box, '采样间隔改成60秒')
    await user.click(screen.getByRole('button', { name: '发送' }))
    expect(await screen.findByText('参数修改提案')).toBeVisible()
    expect(mock.propose).toHaveBeenCalledWith(expect.objectContaining({ id: 'config-1', revision: 1 }), { message: '采样间隔改成60秒' }, expect.any(AbortSignal))
    await user.click(screen.getByRole('button', { name: '取消提案' }))
    expect(screen.getByText('30')).toBeVisible()
    expect(mock.accept).not.toHaveBeenCalled()
  })

  it('checks before preview and does not expose a solver launch action', async () => {
    current.bindings = { 'ambupd:0': 'one', 'upd:0': 'two' }
    mock.check.mockResolvedValue({ revision: 1, ready: true, issues: [], xml: '<config><gen/></config>', sha256: 'a'.repeat(64), note: '仅验证文件完整性。' })
    const user = userEvent.setup(); render(<Harness initial="config-1" />)
    await user.click(await screen.findByRole('button', { name: '检查配置与输入' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '生成 XML 并预览' })).toBeEnabled())
    expect(screen.getAllByText('已核验')).toHaveLength(2)
    await user.click(screen.getByRole('button', { name: '生成 XML 并预览' }))
    expect(await screen.findByRole('region', { name: 'XML 全文' })).toHaveTextContent('<config><gen/></config>')
    expect(screen.getByRole('button', { name: '下载配置包' })).toBeEnabled()
    const open = vi.spyOn(window, 'open').mockImplementation(() => null)
    mock.bundleUrl.mockReturnValue('/api/v1/solver-configurations/config-1/bundle?revision=1')
    await user.click(screen.getByRole('button', { name: '下载配置包' }))
    expect(open).toHaveBeenCalledWith('/api/v1/solver-configurations/config-1/bundle?revision=1', '_blank', 'noopener')
    open.mockRestore()
    expect(screen.queryByRole('button', { name: /开始解算|确认运行/ })).not.toBeInTheDocument()
  })

  it('switching the program invalidates the loaded XML and pending edits', async () => {
    const user = userEvent.setup(); render(<Harness initial="config-1" />)
    expect(await screen.findByRole('combobox', { name: '绑定 ambupd:0' })).toBeVisible()
    await user.click(screen.getByRole('button', { name: /GREAT-PVT/ }))
    expect(screen.queryByRole('combobox', { name: '绑定 ambupd:0' })).not.toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: '任务类型' })).toHaveValue('PPPFLT')
    expect(screen.getByRole('button', { name: '检查配置与输入' })).toBeDisabled()
  })

  it('shows imported original XML in a read-only view', async () => {
    mock.original.mockResolvedValue('<config><!-- retained --></config>')
    const user = userEvent.setup(); render(<Harness initial="config-1" />)
    await user.click(await screen.findByRole('button', { name: '查看原文' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByRole('region', { name: 'XML 全文' })).toHaveTextContent('retained')
    expect(within(dialog).queryByRole('textbox')).not.toBeInTheDocument()
  })

  it('replaces a role with multiple uploaded files instead of retaining the template slot count', async () => {
    current.files = ['one', 'two'].map(id => ({ id, name: `${id}.ambupd`, relative_path: `${id}.ambupd`, size: 20, storage_path: `files/${id}/data`, sha256: 'abc' }))
    mock.replaceFiles.mockResolvedValue({ ...current, revision: 2 })
    const user = userEvent.setup(); render(<Harness initial="config-1" />)
    await user.click(await screen.findByRole('button', { name: '浮点模糊度 AMBUPD' }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('checkbox', { name: 'one.ambupd' }))
    await user.click(within(dialog).getByRole('checkbox', { name: 'two.ambupd' }))
    await user.click(within(dialog).getByRole('button', { name: '保存本类输入' }))
    expect(mock.replaceFiles).toHaveBeenCalledWith(expect.objectContaining({ id: 'config-1', revision: 1 }), 'ambupd', ['one', 'two'], expect.any(AbortSignal))
  })
})

it('matches unique files and leaves ambiguous basenames for explicit selection', () => {
  const file = (id: string, path: string) => ({ id, name: path.split('/').at(-1)!, relative_path: path, size: 10, sha256: 'a', storage_path: `files/${id}/data` })
  const draft = { ...base, files: [file('1', 'a/ABMF_ambupd_2019307'), file('2', 'b/ABMF_ambupd_2019307'), file('3', 'products/upd_wl_2019307_E')] }
  expect(matchSolverInputs(draft)).toEqual({ 'upd:0': '3' })
})
