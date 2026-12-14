import { Button, Dropdown } from 'antd'
import type { ReactNode } from 'react'
import type { ConversationSummary } from '../api/types'

interface Props {
  items: ConversationSummary[]
  busy: boolean
  titles: ReadonlyMap<string, string>
  renameAction?: ReactNode
  onNew: () => void
  onSelect: (id: string) => void
}

export function ConversationActions({ items, busy, titles, renameAction, onNew, onSelect }: Props) {
  const options = items.map(item => ({ key: item.id, label: titles.get(item.id) ?? item.custom_title ?? item.title }))
  return <div className="conversation-actions">
    {renameAction}
    <Dropdown trigger={['click']} disabled={busy || !items.length} menu={{ items: options, onClick: ({ key }) => onSelect(key) }}>
      <Button size="small" aria-label="历史对话" disabled={busy || !items.length}>历史对话</Button>
    </Dropdown>
    <Button size="small" disabled={busy} onClick={onNew}>新建对话</Button>
  </div>
}
