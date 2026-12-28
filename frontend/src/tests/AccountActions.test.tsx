import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AccountActions } from '../components/AccountActions'

afterEach(() => vi.restoreAllMocks())

describe('AccountActions', () => {
  it('shows the member only the safe categories and outstanding item count', async () => {
    const member = { id: 2, username: 'member', role: 'member', handover: { libraries: 2, devices: 1, unknown: 6 } }
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify(member)))
    await act(async () => { render(<AccountActions />) })
    fireEvent.click(screen.getByRole('button', { name: '待交接 3' }))
    expect(screen.getByText('与管理员确认知识库移交和接收人（2）')).toBeInTheDocument()
    expect(screen.queryByText(/unknown/)).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: '账号管理' })).not.toBeInTheDocument()
  })

  it.each([
    { id: 2, username: 'member', role: 'member' },
    { role: 'admin' },
    null,
  ])('keeps account settings but hides management for unconfirmed admins: %j', async identity => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify(identity)))
    await act(async () => { render(<AccountActions />) })
    expect(screen.queryByRole('link', { name: '账号管理' })).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: '账号设置' })).toHaveAttribute('href', '/account')
  })

  it('does not expose management on a failed identity check', async () => {
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new TypeError('offline'))
    await act(async () => { render(<AccountActions />) })
    expect(screen.queryByRole('link', { name: '账号管理' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '退出登录' })).toHaveAttribute('type', 'submit')
  })
})
