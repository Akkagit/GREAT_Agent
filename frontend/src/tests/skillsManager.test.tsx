import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { SkillsManager } from '../components/SkillsManager'
import { skillsApi, type Skill } from '../api/skills'
import { selectOption } from './selectOption'

const installed: Skill = { id: 'station', name: '测站检查', source: 'github', description: '核对数据', reference: 'owner/repo', origin_url: '', enabled: true, installed: true, version_id: 'v1', version: 'rev1', sha256: 'abcd', installed_by: 'user', files: [{ path: 'SKILL.md', size: 80, sha256: 'abcd' }], compatibility: { mode: 'instructions_only', notes: ['可读取说明'] } }
afterEach(() => vi.restoreAllMocks())

vi.mock('../components/ToolServicesHome', () => ({ ToolServicesHome: () => <section aria-label="连接中心" /> }))

it('switches in place between all three skill sections without changing workspace', async () => {
  vi.spyOn(skillsApi, 'list').mockResolvedValue({ items: [], can_manage: false })
  const user = userEvent.setup(); render(<SkillsManager />)
  const url = window.location.href
  await user.click(screen.getByRole('button', { name: '技能管理' }))
  const dialog = await screen.findByRole('dialog')
  await user.click(screen.getByRole('button', { name: '连接中心' }))
  expect(dialog).toContainElement(screen.getByRole('region', { name: '连接中心' }))
  expect(screen.getByRole('button', { name: '连接中心' })).toHaveAttribute('aria-pressed', 'true')
  await user.click(screen.getByRole('button', { name: '发现技能' }))
  expect(screen.queryByRole('region', { name: '连接中心' })).toBeNull()
  expect(screen.getByRole('dialog')).toBe(dialog)
  expect(window.location.href).toBe(url)
})

it.each([
  ['skillhub', '腾讯 SkillHub', '@author/stations'],
  ['clawhub', 'ClawHub', 'https://clawhub.ai/author/stations'],
] as const)('searches %s keywords and previews exact provider references', async (source, label, reference) => {
  vi.spyOn(skillsApi, 'list').mockResolvedValue({ items: [], can_manage: false })
  const search = vi.spyOn(skillsApi, 'search').mockResolvedValue({ items: [] })
  const preview = vi.spyOn(skillsApi, 'preview').mockResolvedValue({ source, version: '1', preview_id: 'p', candidates: [] })
  const user = userEvent.setup(); render(<SkillsManager />)
  await user.click(screen.getByRole('button', { name: '技能管理' }))
  await user.click(await screen.findByRole('button', { name: '发现技能' }))
  await selectOption(user, '技能来源', label)
  const field = screen.getByRole('textbox', { name: '技能搜索词' })
  fireEvent.change(field, { target: { value: 'stations' } })
  await user.click(screen.getByRole('button', { name: '搜索' }))
  expect(search).toHaveBeenCalledWith(source, 'stations')
  fireEvent.change(field, { target: { value: reference } })
  await user.click(screen.getByRole('button', { name: '解析链接' }))
  expect(preview).toHaveBeenCalledWith(source, reference)
  expect(search).toHaveBeenCalledTimes(1)
})
it('requires an explicit entry in a multi-skill repository and lets a regular user install and export it', async () => {
  vi.spyOn(skillsApi, 'list').mockResolvedValue({ items: [], can_manage: false })
  const preview = vi.spyOn(skillsApi, 'preview').mockResolvedValue({ preview_id: 'pr', source: 'github', version: 'rev1', candidates: [
    { name: '轨道', description: '', entry_path: 'orbit/SKILL.md' },
    { name: '测站检查', description: '', entry_path: 'station/SKILL.md', files: installed.files, compatibility: installed.compatibility },
  ] })
  const install = vi.spyOn(skillsApi, 'install').mockResolvedValue(installed)
  const user = userEvent.setup(); render(<SkillsManager />)
  await user.click(screen.getByRole('button', { name: '技能管理' }))
  await user.click(await screen.findByRole('button', { name: '发现技能' }))
  fireEvent.change(screen.getByRole('textbox', { name: /GitHub/ }), { target: { value: 'https://github.com/owner/repo' } })
  await user.click(screen.getByRole('button', { name: '解析链接' }))
  expect(preview).toHaveBeenCalledWith('github', 'https://github.com/owner/repo')
  expect(await screen.findByRole('button', { name: '安装到共享库' })).toBeDisabled()
  await user.click(screen.getByRole('radio', { name: /测站检查/ }))
  expect(screen.getByText('可读取说明')).toBeVisible()
  await user.click(screen.getByRole('button', { name: '安装到共享库' }))
  expect(install).toHaveBeenCalledWith('pr', 'station/SKILL.md', undefined)
  await waitFor(() => expect(screen.getByRole('link', { name: '导出 ZIP' })).toHaveAttribute('href', '/api/v1/skills/station/download?version_id=v1'))
  expect(screen.queryByRole('button', { name: '全局停用' })).toBeNull()
})
