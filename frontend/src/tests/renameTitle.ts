import { screen, within } from '@testing-library/react'
import type { UserEvent } from '@testing-library/user-event'

export async function renameTitle(user: UserEvent, label: string, title: string) {
  await user.click(await screen.findByRole('button', { name: label }))
  const modal = (await screen.findByText(label, { exact: true })).closest<HTMLElement>('[role="dialog"]')
  if (!modal) throw new Error(`Dialog not found for ${label}`)
  const dialog = within(modal)
  const input = dialog.getByRole('textbox', { name: '新名称' })
  await user.clear(input)
  await user.type(input, title)
  await user.click(dialog.getByRole('button', { name: '保存名称' }))
}
