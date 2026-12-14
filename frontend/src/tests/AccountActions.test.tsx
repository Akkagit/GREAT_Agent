import { act, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AccountActions } from '../components/AccountActions'

afterEach(() => vi.restoreAllMocks())

describe('AccountActions', () => {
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
