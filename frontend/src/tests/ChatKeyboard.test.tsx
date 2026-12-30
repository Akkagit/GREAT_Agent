import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { ChatPanel } from '../components/ChatPanel'

describe('chat composer keyboard', () => {
  it('sends a trimmed message once on Enter and clears the input', async () => {
    const user = userEvent.setup()
    const onSend = vi.fn(async () => {})
    render(<ChatPanel messages={[]} busy={false} onSend={onSend} />)
    const input = screen.getByRole('textbox', { name: 'Message' })
    await user.type(input, '  请解释双频组合  ')
    await user.keyboard('{Enter}')
    expect(onSend).toHaveBeenCalledExactlyOnceWith('请解释双频组合')
    expect(input).toHaveValue('')
  })

  it('inserts a newline on Alt+Enter and sends the complete multiline message on Enter', async () => {
    const user = userEvent.setup()
    const onSend = vi.fn(async () => {})
    render(<ChatPanel messages={[]} busy={false} onSend={onSend} />)
    const input = screen.getByRole('textbox', { name: 'Message' })
    expect(input).not.toHaveAttribute('rows', '3')
    await user.type(input, '第一行')
    await user.keyboard('{Alt>}{Enter}{/Alt}')
    await user.type(input, '第二行')
    expect(input).toHaveValue('第一行\n第二行')
    expect(onSend).not.toHaveBeenCalled()
    await user.keyboard('{Enter}')
    expect(onSend).toHaveBeenCalledExactlyOnceWith('第一行\n第二行')
    expect(input).toHaveValue('')
  })

  it.each([
    { isComposing: true },
    { keyCode: 229 },
  ])('leaves IME confirmation Enter untouched: %j', async composition => {
    const user = userEvent.setup()
    const onSend = vi.fn(async () => {})
    render(<ChatPanel messages={[]} busy={false} onSend={onSend} />)
    const input = screen.getByRole('textbox', { name: 'Message' })
    await user.type(input, '中文问题')
    expect(fireEvent.keyDown(input, { key: 'Enter', code: 'Enter', ...composition })).toBe(true)
    expect(onSend).not.toHaveBeenCalled()
    expect(input).toHaveValue('中文问题')
    await user.keyboard('{Enter}')
    expect(onSend).toHaveBeenCalledExactlyOnceWith('中文问题')
  })

  it('replaces the selected text with a newline and keeps typing at the insertion point', async () => {
    const user = userEvent.setup()
    const onSend = vi.fn(async () => {})
    render(<ChatPanel messages={[]} busy={false} onSend={onSend} />)
    const input = screen.getByRole<HTMLTextAreaElement>('textbox', { name: 'Message' })
    await user.type(input, '第一行替换最后一行')
    input.setSelectionRange(3, 5)
    await user.keyboard('{Alt>}{Enter}{/Alt}第二行')
    expect(input).toHaveValue('第一行\n第二行最后一行')
    expect(onSend).not.toHaveBeenCalled()
  })

  it('preserves the empty-message and busy submission guards without adding newlines', async () => {
    const user = userEvent.setup()
    const onSend = vi.fn(async () => {})
    const page = render(<ChatPanel messages={[]} busy={false} onSend={onSend} />)
    const input = screen.getByRole('textbox', { name: 'Message' })
    await user.type(input, '   {Enter}')
    expect(onSend).not.toHaveBeenCalled()
    expect(input).toHaveValue('   ')
    page.rerender(<ChatPanel messages={[]} busy onSend={onSend} />)
    await user.clear(input)
    await user.type(input, '待发送问题{Enter}')
    expect(onSend).not.toHaveBeenCalled()
    expect(input).toHaveValue('待发送问题')
  })

  it('does not send or insert a newline for a held Enter key', async () => {
    const user = userEvent.setup()
    const onSend = vi.fn(async () => {})
    render(<ChatPanel messages={[]} busy={false} onSend={onSend} />)
    const input = screen.getByRole('textbox', { name: 'Message' })
    await user.type(input, '待发送问题')
    expect(fireEvent.keyDown(input, { key: 'Enter', code: 'Enter', repeat: true })).toBe(false)
    expect(onSend).not.toHaveBeenCalled()
    expect(input).toHaveValue('待发送问题')
    await user.keyboard('{Enter}')
    expect(onSend).toHaveBeenCalledExactlyOnceWith('待发送问题')
  })
})
