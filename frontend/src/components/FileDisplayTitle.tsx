import { Dropdown } from 'antd'
import { RenameTitleButton } from './RenameTitleButton'

interface Props {
  title: string
  originalTitle: string
  originalLabel?: string
  label?: string
  disabled?: boolean
  onSave: (title: string) => Promise<void>
  onOpen?: () => void
}

export function FileDisplayTitle({
  title, originalTitle, originalLabel = '原文件名', label = '文件', disabled, onSave, onOpen,
}: Props) {
  return <RenameTitleButton label={label} title={title} fieldLabel="GREAT 显示标题"
    original={{ label: originalLabel, title: originalTitle }} onSave={onSave}
    renderTrigger={open => <Dropdown trigger={['contextMenu']} disabled={disabled}
      menu={{ items: [{ key: 'rename', label: '重命名' }], onClick: open }}>
      <button type="button" className="file-display-title" disabled={disabled} title={title}
        aria-keyshortcuts="F2" onClick={onOpen ?? open} onKeyDown={event => {
          if (event.key === 'F2') { event.preventDefault(); open() }
        }}>{title}</button>
    </Dropdown>} />
}
